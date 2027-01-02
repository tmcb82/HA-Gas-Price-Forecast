"""SQLite archive for independent, location-scoped history and learning."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from threading import RLock

from .engine import fuel_storage
from .const import FUELS
from . import maintenance

DATABASE_DIRECTORY = "gas_price_forecast"
DATABASE_FILENAME = "gas_price_forecast.db"
WORKING_DAYS = 450
_LOCK = RLock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS locations (
    entry_id TEXT PRIMARY KEY,
    cached TEXT
);
CREATE TABLE IF NOT EXISTS prices (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    training_price REAL,
    observed_price REAL,
    PRIMARY KEY(entry_id, day)
);
CREATE TABLE IF NOT EXISTS market (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY(entry_id, provider, kind, day)
);
CREATE TABLE IF NOT EXISTS provider_state (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    metadata TEXT NOT NULL,
    PRIMARY KEY(entry_id, provider)
);
CREATE TABLE IF NOT EXISTS forecasts (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    forecast_key TEXT NOT NULL,
    origin TEXT NOT NULL,
    record TEXT NOT NULL,
    PRIMARY KEY(entry_id, forecast_key)
);
CREATE INDEX IF NOT EXISTS forecasts_origin ON forecasts(entry_id, origin);
CREATE VIEW IF NOT EXISTS daily_price_changes AS
SELECT current.entry_id, current.day, previous.observed_price AS previous_price,
       current.observed_price AS price,
       ROUND(current.observed_price - previous.observed_price, 4) AS change
FROM prices current JOIN prices previous
ON previous.entry_id = current.entry_id AND previous.day = date(current.day, '-1 day')
WHERE current.observed_price IS NOT NULL AND previous.observed_price IS NOT NULL;
"""


_AI_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_daily (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    agent TEXT NOT NULL,
    record TEXT NOT NULL,
    PRIMARY KEY(entry_id,day)
);
CREATE TABLE IF NOT EXISTS ai_trials (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    horizon TEXT NOT NULL,
    agent TEXT NOT NULL,
    provider TEXT NOT NULL,
    mode TEXT NOT NULL,
    threshold REAL NOT NULL,
    target TEXT NOT NULL,
    origin_price REAL NOT NULL,
    baseline_change REAL NOT NULL,
    candidate_change REAL NOT NULL,
    applied_change REAL NOT NULL,
    weight REAL NOT NULL,
    actual_change REAL,
    PRIMARY KEY(entry_id,day,horizon)
);
CREATE INDEX IF NOT EXISTS ai_trial_target ON ai_trials(entry_id,target) WHERE actual_change IS NULL;
"""


# Preserve all v1/v2 rows under regular and keep one atomic schema upgrade.
_FUEL_MIGRATION = """
BEGIN IMMEDIATE;
DROP VIEW IF EXISTS daily_price_changes;
ALTER TABLE prices RENAME TO prices_v2;
CREATE TABLE prices (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    training_price REAL,
    observed_price REAL,
    fuel TEXT NOT NULL DEFAULT 'regular',
    PRIMARY KEY(entry_id,fuel,day)
);
INSERT INTO prices(entry_id,day,training_price,observed_price)
SELECT entry_id,day,training_price,observed_price FROM prices_v2;
DROP TABLE prices_v2;
CREATE VIEW daily_price_changes AS
SELECT current.entry_id,current.day,previous.observed_price AS previous_price,
       current.observed_price AS price,
       ROUND(current.observed_price-previous.observed_price,4) AS change,
       current.fuel
FROM prices current JOIN prices previous
ON previous.entry_id=current.entry_id AND previous.fuel=current.fuel AND previous.day=date(current.day,'-1 day')
WHERE current.observed_price IS NOT NULL AND previous.observed_price IS NOT NULL;
DROP INDEX IF EXISTS ai_trial_target;
ALTER TABLE ai_trials RENAME TO ai_trials_v2;
CREATE TABLE ai_trials (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    horizon TEXT NOT NULL,
    agent TEXT NOT NULL,
    provider TEXT NOT NULL,
    mode TEXT NOT NULL,
    threshold REAL NOT NULL,
    target TEXT NOT NULL,
    origin_price REAL NOT NULL,
    baseline_change REAL NOT NULL,
    candidate_change REAL NOT NULL,
    applied_change REAL NOT NULL,
    weight REAL NOT NULL,
    actual_change REAL,
    fuel TEXT NOT NULL DEFAULT 'regular',
    PRIMARY KEY(entry_id,fuel,day,horizon)
);
INSERT INTO ai_trials(entry_id,day,horizon,agent,provider,mode,threshold,target,origin_price,
    baseline_change,candidate_change,applied_change,weight,actual_change)
SELECT entry_id,day,horizon,agent,provider,mode,threshold,target,origin_price,
    baseline_change,candidate_change,applied_change,weight,actual_change FROM ai_trials_v2;
DROP TABLE ai_trials_v2;
CREATE INDEX ai_trial_target ON ai_trials(entry_id,fuel,target) WHERE actual_change IS NULL;
PRAGMA user_version=3;
COMMIT;
"""


# Keep the original one-per-day claim and archive explicitly requested extra
# attempts separately. Existing observations and learning rows are untouched.
_MANUAL_AI_MIGRATION = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS ai_manual (
    id INTEGER PRIMARY KEY,
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    agent TEXT NOT NULL,
    record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_manual_latest ON ai_manual(entry_id,day,id);
PRAGMA user_version=4;
COMMIT;
"""

# Consolidate old daily/manual reports into one chronological archive.
# Legacy reports have no time window; they never consume a new slot.
_AI_WINDOWS_MIGRATION = """
BEGIN IMMEDIATE;
CREATE TABLE ai_updates (
    id INTEGER PRIMARY KEY,
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    slot INTEGER CHECK(slot BETWEEN 0 AND 2),
    agent TEXT NOT NULL,
    record TEXT NOT NULL,
    UNIQUE(entry_id,day,slot)
);
INSERT INTO ai_updates(entry_id,day,agent,record)
SELECT entry_id,day,agent,record FROM ai_daily ORDER BY day,entry_id;
INSERT INTO ai_updates(entry_id,day,agent,record)
SELECT entry_id,day,agent,record FROM ai_manual ORDER BY id;
DROP TABLE ai_manual;
DROP TABLE ai_daily;
CREATE INDEX ai_updates_latest ON ai_updates(entry_id,day DESC,id DESC);
PRAGMA user_version=5;
COMMIT;
"""

# Each analyzer has its own immutable daily trial. A shared, non-null report
# ID marks comparisons taken against the same retail/model snapshot.
_AI_COMPARISON_MIGRATION = """
BEGIN IMMEDIATE;
DROP INDEX IF EXISTS ai_trial_target;
ALTER TABLE ai_trials RENAME TO ai_trials_v5;
CREATE TABLE ai_trials (
    entry_id TEXT NOT NULL REFERENCES locations(entry_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    horizon TEXT NOT NULL,
    agent TEXT NOT NULL,
    provider TEXT NOT NULL,
    mode TEXT NOT NULL,
    threshold REAL NOT NULL,
    target TEXT NOT NULL,
    origin_price REAL NOT NULL,
    baseline_change REAL NOT NULL,
    candidate_change REAL NOT NULL,
    applied_change REAL NOT NULL,
    weight REAL NOT NULL,
    actual_change REAL,
    fuel TEXT NOT NULL DEFAULT 'regular',
    report_id INTEGER,
    PRIMARY KEY(entry_id,fuel,day,horizon,agent)
);
INSERT INTO ai_trials(entry_id,day,horizon,agent,provider,mode,threshold,target,origin_price,
    baseline_change,candidate_change,applied_change,weight,actual_change,fuel)
SELECT entry_id,day,horizon,agent,provider,mode,threshold,target,origin_price,
    baseline_change,candidate_change,applied_change,weight,actual_change,fuel FROM ai_trials_v5;
DROP TABLE ai_trials_v5;
CREATE INDEX ai_trial_target ON ai_trials(entry_id,fuel,target) WHERE actual_change IS NULL;
PRAGMA user_version=6;
COMMIT;
"""

_AI_ATTEMPTS = """
SELECT day,agent,record,slot,id FROM ai_updates WHERE entry_id=? AND day<=?
ORDER BY day DESC,id DESC
"""


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def successful_ai_timestamp(record):
    """Return the UTC completion timestamp of a successful research report."""
    if not isinstance(record,dict) or record.get("status") not in ("complete","no_evidence"):
        return None
    try:
        stamp=datetime.fromisoformat(record.get("checked_at"))
        if stamp.tzinfo is None:
            return None
        return stamp.astimezone(timezone.utc).isoformat()
    except (TypeError,ValueError,OverflowError):
        return None


def _market_cutoff(today):
    try:
        return today.replace(year=today.year-5).isoformat()
    except ValueError:
        return today.replace(year=today.year-5, day=28).isoformat()


class HistoryDatabase:
    """All operations are synchronous; callers run them in HA's executor."""

    def __init__(self, path):
        self.path = Path(path)
        self._closed = False
        self._saved = None
        self._trial_day = None
        self._trial_keys = set()

    @contextmanager
    def _connection(self):
        # The recovery guard runs before any connection is allowed to write.
        maintenance.recover_interrupted(self.path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Create new history files with owner-only permissions. Preserve the
        # permissions of existing files (which may be managed by the host).
        try:
            fd=os.open(self.path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=30)) as con:
            con.execute("PRAGMA foreign_keys=ON")
            version=con.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6):
                raise sqlite3.DatabaseError("Unsupported Gas Price Forecast database version")
            if version == 0:
                con.executescript(_SCHEMA)
            if version<2:
                con.executescript(_AI_SCHEMA)
                con.execute("PRAGMA user_version=2")
                con.commit()
            if version<3:
                con.executescript(_FUEL_MIGRATION)
            if version<4:
                con.executescript(_MANUAL_AI_MIGRATION)
            if version<5:
                con.executescript(_AI_WINDOWS_MIGRATION)
            if version<6:
                con.executescript(_AI_COMPARISON_MIGRATION)
            with con:
                yield con

    def _delta(self, state, key):
        """Skip unchanged working rows; retain a snapshot only after commit."""
        # Remember only rows that could have been committed. This permits
        # incremental updates across midnight without dropping future-dated
        # observations when their date eventually becomes current.
        today=key[2]
        end=today.isoformat()
        start=_market_cutoff(today)
        previous=self._saved[1] if self._saved and self._saved[0][:2]==key[:2] and self._saved[0][2]<=today else {}
        history={f:{d:v for d,v in rows.items() if d<=end} for f,rows in state.get("history",{}).items()}
        observed={f:{d:v for d,v in rows.items() if d<=end} for f,rows in state.get("observed",{}).items()}
        market={k:{d:v for d,v in rows.items() if start<=d<=end} for k,rows in state.get("market",{}).items()}
        ledger=state.get("forecast_ledger",{})
        old_h=previous.get("history",{})
        old_o=previous.get("observed",{})
        old_m=previous.get("market",{})
        old_l=previous.get("ledger",{})
        changed_history={}; changed_observed={}
        for fuel in history.keys()|observed.keys():
            h=history.get(fuel,{}); o=observed.get(fuel,{})
            ph=old_h.get(fuel,{}); po=old_o.get(fuel,{})
            days={d for d in h.keys()|o.keys() if h.get(d)!=ph.get(d) or o.get(d)!=po.get(d)}
            changed_history[fuel]={d:h[d] for d in days if d in h}
            changed_observed[fuel]={d:o[d] for d in days if d in o}
        changed={k:r for k,r in ledger.items() if old_l.get(k)!=r}
        delta={**state,"history":changed_history,"observed":changed_observed,
               "market":{k:{d:v for d,v in series.items() if old_m.get(k,{}).get(d)!=v}
                         for k,series in market.items()},
               "forecast_ledger":changed}
        snapshot={"history":history,"observed":observed,"market":market,
                  "ledger":{k:deepcopy(r) if k in changed else old_l[k] for k,r in ledger.items()}}
        return delta,snapshot

    def _write(self, con, entry_id, state, provider, today):
        cached=state.get("cached")
        con.execute("""INSERT INTO locations(entry_id,cached) VALUES(?,?)
            ON CONFLICT(entry_id) DO UPDATE SET cached=excluded.cached
            WHERE cached IS NOT excluded.cached""",(entry_id,_json(cached)))
        history=state.get("history",{})
        observed=state.get("observed",{})
        end=today.isoformat()
        prices=((entry_id,day,history.get(fuel,{}).get(day),observed.get(fuel,{}).get(day),fuel)
                for fuel in history.keys()|observed.keys() if fuel in FUELS
                for day in history.get(fuel,{}).keys()|observed.get(fuel,{}).keys() if day<=end)
        con.executemany("""INSERT INTO prices(entry_id,day,training_price,observed_price,fuel) VALUES(?,?,?,?,?)
            ON CONFLICT(entry_id,fuel,day) DO UPDATE SET
            training_price=COALESCE(excluded.training_price,prices.training_price),
            observed_price=COALESCE(excluded.observed_price,prices.observed_price)
            WHERE (excluded.training_price IS NOT NULL AND excluded.training_price IS NOT prices.training_price)
              OR (excluded.observed_price IS NOT NULL AND excluded.observed_price IS NOT prices.observed_price)""",prices)
        market_cutoff=_market_cutoff(today)
        observations=((entry_id,provider,kind,day,value)
                      for kind,series in state.get("market",{}).items()
                      for day,value in series.items() if market_cutoff<=day<=end)
        con.executemany("""INSERT INTO market VALUES(?,?,?,?,?)
            ON CONFLICT(entry_id,provider,kind,day) DO UPDATE SET value=excluded.value
            WHERE value IS NOT excluded.value""",observations)
        con.execute("DELETE FROM market WHERE entry_id=? AND day<?",(entry_id,market_cutoff))
        metadata={key:state.get(key) for key in ("market_sources","advanced_checked","advanced_errors")}
        con.execute("""INSERT INTO provider_state VALUES(?,?,?)
            ON CONFLICT(entry_id,provider) DO UPDATE SET metadata=excluded.metadata
            WHERE metadata IS NOT excluded.metadata""",(entry_id,provider,_json(metadata)))
        records=((entry_id,key,record["origin"],_json(record))
                 for key,record in state.get("forecast_ledger",{}).items()
                 if record.get("fuel") in FUELS)
        con.executemany("""INSERT INTO forecasts VALUES(?,?,?,?)
            ON CONFLICT(entry_id,forecast_key) DO UPDATE SET record=excluded.record
            WHERE record IS NOT excluded.record""",records)
        # Score previously issued AI pairs even if AI assistance is later disabled.
        con.execute("""UPDATE ai_trials SET actual_change=ROUND(
            (SELECT observed_price FROM prices WHERE prices.entry_id=ai_trials.entry_id AND prices.fuel=ai_trials.fuel AND prices.day=ai_trials.target)-origin_price,4)
            WHERE entry_id=? AND target<=? AND actual_change IS NULL AND EXISTS
            (SELECT 1 FROM prices WHERE prices.entry_id=ai_trials.entry_id AND prices.fuel=ai_trials.fuel AND prices.day=ai_trials.target AND observed_price IS NOT NULL)""",
            (entry_id,today.isoformat()))

    def _load(self, con, entry_id, provider, today):
        day=today.isoformat()
        cutoff=(today-timedelta(days=WORKING_DAYS)).isoformat()
        row=con.execute("SELECT cached FROM locations WHERE entry_id=?",(entry_id,)).fetchone()
        cached=json.loads(row[0]) if row and row[0] is not None else None
        history={"regular":{}}; observed={"regular":{}}
        for fuel,d,training,actual in con.execute(
            "SELECT fuel,day,training_price,observed_price FROM prices WHERE entry_id=? AND day BETWEEN ? AND ? ORDER BY fuel,day",
            (entry_id,cutoff,day)):
            if training is not None:
                history.setdefault(fuel,{})[d]=training
            if actual is not None:
                observed.setdefault(fuel,{})[d]=actual
        market={}
        for kind,d,value in con.execute(
            "SELECT kind,day,value FROM market WHERE entry_id=? AND provider=? AND day BETWEEN ? AND ? ORDER BY kind,day",
            (entry_id,provider,cutoff,day)):
            market.setdefault(kind,{})[d]=value
        row=con.execute("SELECT metadata FROM provider_state WHERE entry_id=? AND provider=?",(entry_id,provider)).fetchone()
        metadata=json.loads(row[0]) if row else {}
        ledger={key:json.loads(record) for key,record in con.execute(
            "SELECT forecast_key,record FROM forecasts WHERE entry_id=? AND origin BETWEEN ? AND ? ORDER BY origin,forecast_key",
            (entry_id,cutoff,day))}
        # Search past failed/interrupted attempts for the last valid completion.
        last_success=None
        for _,_,record,_,_ in con.execute(_AI_ATTEMPTS,(entry_id,day)):
            try:
                last_success=successful_ai_timestamp(json.loads(record))
            except (TypeError,ValueError):
                continue
            if last_success is not None:
                break
        return {"history":history,"observed":observed,"cached":cached,
                "last_successful_ai_update":last_success,
                "market":market,"provider":provider,"forecast_ledger":ledger,
                "market_sources":metadata.get("market_sources") or {},
                "advanced_checked":metadata.get("advanced_checked"),"advanced_errors":metadata.get("advanced_errors") or {}}

    def load_or_migrate(self, entry_id, provider, legacy, today):
        """Import the old store once, transactionally; subsequent loads prefer SQLite."""
        with _LOCK, self._connection() as con:
            self._saved=None
            self._trial_day=None
            self._trial_keys.clear()
            if not con.execute("SELECT 1 FROM locations WHERE entry_id=?",(entry_id,)).fetchone():
                saved=fuel_storage(legacy or {})
                self._write(con,entry_id,saved,saved.get("provider") or provider,today)
            return self._load(con,entry_id,provider,today)

    def save(self, entry_id, provider, state, today):
        """Upsert working observations without deleting older archived learning."""
        with _LOCK:
            if self._closed:
                return {}
            key=(entry_id,provider,today)
            delta,snapshot=self._delta(state,key)
            with self._connection() as con:
                self._write(con,entry_id,delta,provider,today)
                counts={
                    "price_days":con.execute("SELECT COUNT(*) FROM prices WHERE entry_id=?",(entry_id,)).fetchone()[0],
                    "observed_days":con.execute("SELECT COUNT(*) FROM prices WHERE entry_id=? AND observed_price IS NOT NULL",(entry_id,)).fetchone()[0],
                    "forecast_records":con.execute("SELECT COUNT(*) FROM forecasts WHERE entry_id=?",(entry_id,)).fetchone()[0],
                    "market_observations":con.execute("SELECT COUNT(*) FROM market WHERE entry_id=?",(entry_id,)).fetchone()[0],
                }
            self._saved=(key,snapshot)
            # Measure after the transaction commits and its connection closes.
            counts["database_size_bytes"]=self.size_bytes()
            return counts

    def size_bytes(self):
        """Total logical file size, including existing SQLite sidecar files."""
        with _LOCK:
            try:
                total=self.path.stat().st_size
                for suffix in ("-journal","-wal","-shm"):
                    try:
                        total+=Path(str(self.path)+suffix).stat().st_size
                    except FileNotFoundError:
                        pass
                return total
            except OSError:
                # A size diagnostic must not cause an otherwise successful poll to fail.
                return None

    def repack_estimate(self):
        """Read-only preview, including the actual SQLite free-page count."""
        if maintenance.REPACK_LOCK.locked():
            return {"status":"busy"}
        with _LOCK:
            if self._closed:
                return {"status":"unavailable"}
            return maintenance.estimate(self.path)

    def repack(self):
        """Maintenance is serialized across every configured location."""
        if not maintenance.REPACK_LOCK.acquire(blocking=False):
            return {"status":"busy"}
        try:
            with _LOCK:
                if self._closed:
                    return {"status":"unavailable"}
                result=maintenance.repack(self.path)
                backups=maintenance.backup_bytes(self.path)
                return {**result,"backup_bytes":backups,"backup_retained":bool(backups)}
        finally:
            maintenance.REPACK_LOCK.release()

    def latest_ai(self, entry_id, day):
        with _LOCK:
            if self._closed:
                return None
            with self._connection() as con:
                row=con.execute(_AI_ATTEMPTS+" LIMIT 1",(entry_id,day)).fetchone()
                return {**json.loads(row[2]),"day":row[0],"agent":row[1],"slot":row[3],"report_id":row[4]} if row else None

    def claim_ai_update(self, entry_id, day, agent, slot, trigger="scheduled"):
        """Atomically reserve one window, or archive an explicit extra manual request."""
        if slot is not None and (type(slot) is not int or not 0<=slot<=2):
            raise ValueError("Invalid news research window")
        if slot is None and trigger!="manual":
            raise ValueError("Only manual requests may omit the window")
        with _LOCK:
            if self._closed:
                return None
            with self._connection() as con:
                cursor=con.execute("INSERT OR IGNORE INTO ai_updates(entry_id,day,slot,agent,record) VALUES(?,?,?,?,?)",
                    (entry_id,day,slot,agent,_json({"status":"started","trigger":trigger})))
                return cursor.lastrowid if cursor.rowcount==1 else None

    def complete_ai_update(self, entry_id, attempt_id, agent, result):
        """Save the claimed attempt without overwriting any other report."""
        with _LOCK:
            if self._closed:
                return
            with self._connection() as con:
                con.execute("UPDATE ai_updates SET record=? WHERE entry_id=? AND id=? AND agent=?",
                    (_json(result),entry_id,attempt_id,agent))

    def ai_feedback(self, entry_id, day, observed, agent, provider, mode, threshold, fuel="regular"):
        """Return scored trials for a single analyzer."""
        return self.ai_feedback_many(entry_id,day,observed,(agent,),provider,mode,threshold,fuel)[agent]

    def ai_feedback_many(self, entry_id, day, observed, agents, provider, mode, threshold, fuel="regular"):
        """Score and retrieve independent analyzer trials in one SQLite transaction."""
        agents=tuple(dict.fromkeys(agents))
        result={agent:[] for agent in agents}
        if not agents:
            return result
        cutoff=(date.fromisoformat(day)-timedelta(days=180)).isoformat()
        placeholders=",".join("?" for _ in agents)
        with _LOCK:
            if self._closed:
                return result
            with self._connection() as con:
                pending=con.execute(f"""SELECT day,horizon,target,origin_price,agent FROM ai_trials
                    WHERE entry_id=? AND fuel=? AND agent IN ({placeholders})
                    AND actual_change IS NULL AND target<=? AND day>=?""",(entry_id,fuel,*agents,day,cutoff))
                updates=[]
                for origin,horizon,target,price,agent in pending:
                    actual=observed.get(target)
                    if actual is not None:
                        updates.append((round(actual-price,4),entry_id,fuel,origin,horizon,agent))
                con.executemany("UPDATE ai_trials SET actual_change=? WHERE entry_id=? AND fuel=? AND day=? AND horizon=? AND agent=? AND actual_change IS NULL",updates)
                con.row_factory=sqlite3.Row
                # Reuse one connection but return the same compact row shape
                # and indexed ordered query as independent analyzer reads.
                for agent in agents:
                    result[agent]=[dict(row) for row in con.execute("""SELECT day,horizon,target,origin_price,baseline_change,candidate_change,actual_change,report_id
                        FROM ai_trials WHERE entry_id=? AND fuel=? AND day>=? AND target<=? AND agent=? AND provider=? AND mode=? AND threshold=?
                        AND actual_change IS NOT NULL ORDER BY day,horizon""",(entry_id,fuel,cutoff,day,agent,provider,mode,threshold))]
        return result

    def record_ai_trials(self, entry_id, day, agent, provider, mode, threshold, trials, fuel="regular",report_id=None):
        """Compatibility helper: record a single analyzer's first daily trial."""
        self.record_ai_comparisons(entry_id,day,provider,mode,threshold,{agent:trials},fuel,report_id)

    def record_ai_comparisons(self, entry_id, day, provider, mode, threshold, comparisons, fuel="regular",report_id=None):
        """Atomically archive both candidates; never replace a first daily trial."""
        with _LOCK:
            if self._closed:
                return
            # The primary key intentionally freezes the first trial for the
            # day. Remember committed/ignored keys for this entry and day, so
            # subsequent polls do not open SQLite merely to ignore duplicates.
            if self._trial_day!=(entry_id,day):
                self._trial_day=(entry_id,day)
                self._trial_keys.clear()
            pending={(fuel,h,agent):p for agent,trials in comparisons.items() for h,p in trials.items()
                     if (fuel,h,agent) not in self._trial_keys}
            if not pending:
                return
            with self._connection() as con:
                con.executemany("""INSERT OR IGNORE INTO ai_trials
                    (entry_id,day,horizon,agent,provider,mode,threshold,target,origin_price,baseline_change,candidate_change,applied_change,weight,fuel,report_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    ((entry_id,day,h,agent,provider,mode,threshold,p["target"],p["origin_price"],p["baseline_change"],
                      p["candidate_change"],p["applied_change"],p["weight"],grade,report_id)
                     for (grade,h,agent),p in pending.items()))
            # Never cache a failed transaction; the next poll can retry it.
            self._trial_keys.update(pending)

    def close(self):
        """Prevent an unloaded coordinator's in-flight poll from recreating data."""
        with _LOCK:
            self._closed=True
            self._saved=None
            self._trial_keys.clear()

    def remove(self, entry_id, other_entries):
        """Delete one location; unlink owned files only after the last location."""
        with _LOCK:
            self._saved=None
            self._trial_day=None
            self._trial_keys.clear()
            if self.path.exists():
                with self._connection() as con:
                    con.execute("PRAGMA secure_delete=ON")
                    con.execute("DELETE FROM locations WHERE entry_id=?",(entry_id,))
                    remaining=con.execute("SELECT COUNT(*) FROM locations").fetchone()[0]
                # A retained maintenance snapshot may contain the deleted
                # location. Do not keep a duplicate after an explicit removal.
                retained=Path(str(self.path)+maintenance.RETAINED_SUFFIX)
                if retained.exists() or retained.is_symlink():
                    maintenance.remove_copy(retained)
                if remaining or other_entries:
                    return
            elif other_entries:
                return
            for suffix in ("","-journal","-wal","-shm"):
                Path(str(self.path)+suffix).unlink(missing_ok=True)
            for suffix in maintenance.MAINTENANCE_SUFFIXES:
                copy=Path(str(self.path)+suffix)
                if copy.exists() or copy.is_symlink():
                    maintenance.remove_copy(copy)
            try:
                self.path.parent.rmdir()
            except OSError:
                pass  # Never remove unrelated files or directories.
