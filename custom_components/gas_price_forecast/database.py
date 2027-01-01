"""SQLite archive for independent, location-scoped history and learning."""
from contextlib import closing, contextmanager
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from threading import RLock

from .engine import regular_storage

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


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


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

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as con:
            con.execute("PRAGMA foreign_keys=ON")
            version=con.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise sqlite3.DatabaseError("Unsupported Gas Price Forecast database version")
            if version == 0:
                con.executescript(_SCHEMA)
                con.execute("PRAGMA user_version=1")
                con.commit()
            with con:
                yield con

    def _write(self, con, entry_id, state, provider, today):
        cached=state.get("cached")
        con.execute("""INSERT INTO locations(entry_id,cached) VALUES(?,?)
            ON CONFLICT(entry_id) DO UPDATE SET cached=excluded.cached
            WHERE cached IS NOT excluded.cached""",(entry_id,_json(cached)))
        history=state.get("history",{}).get("regular",{})
        observed=state.get("observed",{}).get("regular",{})
        prices=((entry_id,day,history.get(day),observed.get(day))
                for day in history.keys()|observed.keys() if day<=today.isoformat())
        con.executemany("""INSERT INTO prices VALUES(?,?,?,?)
            ON CONFLICT(entry_id,day) DO UPDATE SET
            training_price=COALESCE(excluded.training_price,prices.training_price),
            observed_price=COALESCE(excluded.observed_price,prices.observed_price)
            WHERE (excluded.training_price IS NOT NULL AND excluded.training_price IS NOT prices.training_price)
              OR (excluded.observed_price IS NOT NULL AND excluded.observed_price IS NOT prices.observed_price)""",prices)
        market_cutoff=_market_cutoff(today)
        observations=((entry_id,provider,kind,day,value)
                      for kind,series in state.get("market",{}).items()
                      for day,value in series.items() if market_cutoff<=day<=today.isoformat())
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
                 if record.get("fuel")=="regular")
        con.executemany("""INSERT INTO forecasts VALUES(?,?,?,?)
            ON CONFLICT(entry_id,forecast_key) DO UPDATE SET record=excluded.record
            WHERE record IS NOT excluded.record""",records)

    def _load(self, con, entry_id, provider, today):
        day=today.isoformat()
        cutoff=(today-timedelta(days=WORKING_DAYS)).isoformat()
        row=con.execute("SELECT cached FROM locations WHERE entry_id=?",(entry_id,)).fetchone()
        cached=json.loads(row[0]) if row and row[0] is not None else None
        history={}; observed={}
        for d,training,actual in con.execute(
            "SELECT day,training_price,observed_price FROM prices WHERE entry_id=? AND day BETWEEN ? AND ? ORDER BY day",
            (entry_id,cutoff,day)):
            if training is not None:
                history[d]=training
            if actual is not None:
                observed[d]=actual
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
        return {"history":{"regular":history},"observed":{"regular":observed},"cached":cached,
                "market":market,"provider":provider,"forecast_ledger":ledger,
                "market_sources":metadata.get("market_sources") or {},
                "advanced_checked":metadata.get("advanced_checked"),"advanced_errors":metadata.get("advanced_errors") or {}}

    def load_or_migrate(self, entry_id, provider, legacy, today):
        """Import the old store once, transactionally; subsequent loads prefer SQLite."""
        with _LOCK, self._connection() as con:
            if not con.execute("SELECT 1 FROM locations WHERE entry_id=?",(entry_id,)).fetchone():
                saved=regular_storage(legacy or {})
                self._write(con,entry_id,saved,saved.get("provider") or provider,today)
            return self._load(con,entry_id,provider,today)

    def save(self, entry_id, provider, state, today):
        """Upsert working observations without deleting older archived learning."""
        with _LOCK:
            if self._closed:
                return {}
            with self._connection() as con:
                self._write(con,entry_id,state,provider,today)
                counts={
                    "price_days":con.execute("SELECT COUNT(*) FROM prices WHERE entry_id=?",(entry_id,)).fetchone()[0],
                    "observed_days":con.execute("SELECT COUNT(*) FROM prices WHERE entry_id=? AND observed_price IS NOT NULL",(entry_id,)).fetchone()[0],
                    "forecast_records":con.execute("SELECT COUNT(*) FROM forecasts WHERE entry_id=?",(entry_id,)).fetchone()[0],
                    "market_observations":con.execute("SELECT COUNT(*) FROM market WHERE entry_id=?",(entry_id,)).fetchone()[0],
                }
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

    def close(self):
        """Prevent an unloaded coordinator's in-flight poll from recreating data."""
        with _LOCK:
            self._closed=True

    def remove(self, entry_id, other_entries):
        """Delete one location; unlink owned files only after the last location."""
        with _LOCK:
            if self.path.exists():
                with self._connection() as con:
                    con.execute("PRAGMA secure_delete=ON")
                    con.execute("DELETE FROM locations WHERE entry_id=?",(entry_id,))
                    remaining=con.execute("SELECT COUNT(*) FROM locations").fetchone()[0]
                if remaining or other_entries:
                    return
            elif other_entries:
                return
            for suffix in ("","-journal","-wal","-shm"):
                Path(str(self.path)+suffix).unlink(missing_ok=True)
            try:
                self.path.parent.rmdir()
            except OSError:
                pass  # Never remove unrelated files or directories.
