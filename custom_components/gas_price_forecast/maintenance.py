"""Manual, verified SQLite maintenance. All calls run under the archive lock."""
from contextlib import closing
from itertools import zip_longest
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import time
from threading import Lock

_LOGGER = logging.getLogger(__name__)
REPACK_LOCK = Lock()
MIN_RECLAIM_BYTES = 256 * 1024
MIN_RECLAIM_PERCENT = 5
DISK_MARGIN_BYTES = 4 * 1024 * 1024
BACKUP_SUFFIX = ".repack-backup"
PARTIAL_SUFFIX = ".repack-partial"
RETAINED_SUFFIX = ".repack-retained"
MAINTENANCE_SUFFIXES = (BACKUP_SUFFIX, PARTIAL_SUFFIX, RETAINED_SUFFIX)


class ArchiveIntegrityError(sqlite3.DatabaseError):
    """A definitive error from SQLite's integrity or relationship checks."""


class ArchiveContentError(sqlite3.DatabaseError):
    """The repacked archive's logical contents differ from its snapshot."""


def _path(path, suffix):
    return Path(str(path) + suffix)


def _open(path, *, write=False):
    """Never create or silently follow a symbolic link during maintenance."""
    if path.is_symlink() or not path.is_file():
        raise sqlite3.DatabaseError("Maintenance database is missing or not a regular file")
    mode = "rw" if write else "ro"
    return closing(sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True, timeout=30))


def _sync_dir(path):
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _create_private(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)


def _sync_file(path):
    with path.open("rb") as file:
        os.fsync(file.fileno())


def remove_copy(path):
    # Remove only integration-owned, deterministic maintenance filenames.
    for suffix in ("-journal", "-wal", "-shm", ""):
        _path(path, suffix).unlink(missing_ok=True)
    _sync_dir(path)


def _archive_size(path):
    try:
        return sum(p.stat().st_size for p in (_path(path, suffix) for suffix in ("", "-journal", "-wal", "-shm")) if p.exists())
    except OSError:
        return None


def _has_copy(path):
    return path.exists() or path.is_symlink()


def _scalar(con, sql):
    return con.execute(sql).fetchone()[0]


def estimate(path):
    """Inspect reclaimable whole pages and free disk space without writing."""
    path = Path(path)
    if REPACK_LOCK.locked():
        return {"status": "busy"}
    return _estimate(path)


def _estimate(path):
    if any(_has_copy(_path(path, suffix)) for suffix in (BACKUP_SUFFIX, PARTIAL_SUFFIX)):
        return {"status": "recovery_pending"}
    if not path.is_file() or path.is_symlink():
        return {"status": "unavailable"}
    try:
        with _open(path) as con:
            page_size = _scalar(con, "PRAGMA page_size")
            page_count = _scalar(con, "PRAGMA page_count")
            free_pages = _scalar(con, "PRAGMA freelist_count")
            if _scalar(con, "PRAGMA user_version") != 6:
                return {"status": "unavailable"}
        size = _archive_size(path)
        if size is None:
            return {"status": "unavailable"}
        reclaim = free_pages * page_size
        # Backup plus SQLite's up-to-two-database-size temporary requirement.
        required = 3 * max(size, page_count * page_size) + DISK_MARGIN_BYTES
        available = shutil.disk_usage(path.parent).free
        info = {"before_bytes": size, "after_bytes": size, "estimated_reclaimable_bytes": reclaim,
                "required_free_bytes": required, "free_disk_bytes": available}
        if reclaim < MIN_RECLAIM_BYTES or free_pages * 100 < page_count * MIN_RECLAIM_PERCENT:
            return {**info, "status": "skipped"}
        if available < required:
            return {**info, "status": "insufficient_space"}
        return {**info, "status": "ready"}
    except (OSError, sqlite3.Error):
        return {"status": "unavailable"}


def _verify(con):
    """Check the entire file and relational constraints, not just the header."""
    if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ArchiveIntegrityError("Database integrity validation failed")
    if con.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ArchiveIntegrityError("Database relationship validation failed")
    if _scalar(con, "PRAGMA user_version") != 6:
        raise sqlite3.DatabaseError("Unexpected archive schema version")


def _schema(con):
    return con.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()


def _quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _rows(con, name):
    # All archive tables have primary keys. Order by them so that changes in
    # physical page or rowid order from VACUUM do not affect comparisons.
    columns = con.execute(f"PRAGMA table_info({_quote(name)})").fetchall()
    keys = sorted((column for column in columns if column[5]), key=lambda column: column[5])
    order = ",".join(_quote(column[1]) for column in keys or columns)
    return con.execute(f"SELECT * FROM {_quote(name)} ORDER BY {order}")


def _same_contents(left, right):
    """Compare schema and every stored row, streaming instead of loading history."""
    schema = _schema(left)
    if schema != _schema(right):
        return False
    if _scalar(left, "PRAGMA user_version") != _scalar(right, "PRAGMA user_version"):
        return False
    for kind, name, _, _ in schema:
        if kind != "table":
            continue
        for a, b in zip_longest(_rows(left, name), _rows(right, name)):
            if a != b:
                return False
    return True


def _verify_pair(path, backup):
    with _open(path) as live, _open(backup) as saved:
        _verify(live)
        _verify(saved)
        if not _same_contents(live, saved):
            raise ArchiveContentError("Archive records differ from verified backup")


def _copy(source, destination):
    """Bound SQLite backup lock retries while permitting large healthy copies."""
    busy_since=None
    def progress(status, remaining, total):
        nonlocal busy_since
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if busy_since is None:
                busy_since=time.monotonic()
            elif time.monotonic()-busy_since>=30:
                raise sqlite3.OperationalError("SQLite backup was not able to acquire a lock")
        else:
            busy_since=None
    source.backup(destination,pages=1024,progress=progress,sleep=.05)


def _make_backup(path, partial, backup):
    """Promote only a complete, validated snapshot to the recovery filename."""
    _create_private(partial)
    with _open(path) as live, _open(partial, write=True) as saved:
        _verify(live)
        _copy(live,saved)
        # Each promoted backup must be a self-contained file, even when
        # a host has configured the original database to use WAL mode.
        if _scalar(saved,"PRAGMA journal_mode=DELETE")!="delete":
            raise sqlite3.DatabaseError("Backup journal could not be finalized")
        _verify(saved)
        if not _same_contents(live, saved):
            raise sqlite3.DatabaseError("Backup contents differ from archive")
    if any(_has_copy(_path(partial,suffix)) for suffix in ("-journal","-wal","-shm")):
        raise sqlite3.DatabaseError("Backup has unexpected SQLite sidecar files")
    _sync_file(partial)
    os.replace(partial, backup)
    _sync_dir(backup)


def _vacuum(path):
    with _open(path, write=True) as live:
        live.execute("VACUUM")


def _corrupt(exc):
    return isinstance(exc, ArchiveIntegrityError) or (getattr(exc,"sqlite_errorcode",0) & 0xff) in (
        sqlite3.SQLITE_CORRUPT,sqlite3.SQLITE_NOTADB)


def _restore(path, backup):
    """Restore with SQLite transactions or a verified replacement if corrupt."""
    with _open(backup) as saved:
        _verify(saved)
        if not _has_copy(path):
            if any(_has_copy(_path(path, suffix)) for suffix in ("-journal", "-wal", "-shm")):
                raise sqlite3.DatabaseError("Orphaned SQLite files require manual recovery")
            _create_private(path)
        try:
            with _open(path, write=True) as live:
                _copy(saved,live)
        except sqlite3.DatabaseError as exc:
            if not _corrupt(exc) or path.is_symlink() or not path.is_file() or any(
                    _has_copy(_path(path,suffix)) for suffix in ("-journal","-wal","-shm")):
                raise
            # SQLite cannot write through a destroyed header. Build a private
            # replacement from the verified snapshot, validate it, then swap
            # atomically under the archive lock. Never rename a database
            # with SQLite sidecars or a merely busy/healthy database.
            partial=_path(path,PARTIAL_SUFFIX)
            if _has_copy(partial):
                remove_copy(partial)
            _create_private(partial)
            with _open(partial,write=True) as destination:
                _copy(saved,destination)
                _verify(destination)
                if not _same_contents(saved,destination):
                    raise sqlite3.DatabaseError("Restored copy differs from backup")
            os.chmod(partial,stat.S_IMODE(path.stat().st_mode))
            _sync_file(partial)
            os.replace(partial,path)
            _sync_dir(path)
    _verify_pair(path, backup)


def _retain(backup, retained):
    # The new snapshot has already been verified and is at least as recent
    # as a previous retained snapshot. Preserve it independently of recovery.
    os.replace(backup, retained)
    _sync_dir(retained)


def recover_interrupted(path):
    """Resolve an interrupted run before the integration permits any new writes.

    A promoted backup is known to have been verified. A structurally healthy
    but different live archive is never replaced on restart: it could contain
    newer external data. Both copies are left for recovery in that case.
    """
    path = Path(path)
    backup, partial, retained = (_path(path, suffix) for suffix in MAINTENANCE_SUFFIXES)
    if _has_copy(backup):
        with _open(backup) as saved:
            _verify(saved)
            same = None
            if _has_copy(path):
                try:
                    # Writable open permits SQLite to roll back any hot
                    # journal left by an interrupted VACUUM before checking.
                    with _open(path,write=True) as live:
                        _verify(live)
                        same = _same_contents(live, saved)
                except sqlite3.DatabaseError as exc:
                    # A busy, unavailable, or newer-schema database is not
                    # evidence of corruption. Never restore over it.
                    if not _corrupt(exc):
                        raise
            if same is False:
                raise sqlite3.DatabaseError("Interrupted repack: live data differs; backup retained")
        if same is None:
            _restore(path, backup)
        # The verified live archive is usable; retain the snapshot in case
        # the user needs it, but no longer treat it as a pending rollback.
        _retain(backup, retained)
        _LOGGER.warning("Gas Price Forecast recovered interrupted repack; verified backup retained")
    if _has_copy(partial):
        # A partial copy was never used to modify the live archive.
        with _open(path,write=True) as live:
            _verify(live)
        remove_copy(partial)


def repack(path):
    """Run under the shared archive lock, after explicit user confirmation."""
    path = Path(path)
    info = _estimate(path)
    if info["status"] != "ready":
        return info
    backup, partial, retained = (_path(path, suffix) for suffix in MAINTENANCE_SUFFIXES)
    try:
        _make_backup(path, partial, backup)
        _vacuum(path)
        # Reopen after VACUUM to confirm the real file is readable and all
        # stored prices, forecasts, news and learning records are identical.
        _verify_pair(path, backup)
    except (OSError, sqlite3.Error) as exc:
        _LOGGER.warning("Gas Price Forecast database repack failed: %s", type(exc).__name__)
        if _has_copy(backup):
            try:
                # VACUUM is transactional. Avoid overwriting an unchanged
                # database after a failure; restore only inside this locked run.
                try:
                    _verify_pair(path, backup)
                except (OSError, sqlite3.Error) as failure:
                    if _has_copy(path) and not isinstance(failure,ArchiveContentError) and not _corrupt(failure):
                        # Permission, lock, and I/O failures do not establish
                        # lost data; preserve the backup rather than overwrite.
                        raise
                    _restore(path, backup)
                _retain(backup, retained)
            except (OSError, sqlite3.Error) as recovery:
                _LOGGER.error("Gas Price Forecast database repack recovery requires attention: %s", type(recovery).__name__)
                return {**info, "status": "recovery_required", "after_bytes": _archive_size(path), "backup_retained": True}
            return {**info, "status": "recovered", "after_bytes": _archive_size(path), "backup_retained": True}
        # No verified backup means VACUUM was never started. A partial copy
        # is expendable only after confirming that the original is intact.
        try:
            if _has_copy(partial):
                with _open(path) as live:
                    _verify(live)
                remove_copy(partial)
        except (OSError, sqlite3.Error):
            pass
        return {**info, "status": "failed", "after_bytes": _archive_size(path),
                "backup_retained": _has_copy(retained) or _has_copy(partial)}
    # No data or relationships changed. Remove only now, even if earlier
    # failed runs left a retained copy. A failed cleanup leaves a recoverable
    # pending snapshot rather than silently dropping the only known backup.
    try:
        remove_copy(retained)
        remove_copy(backup)
    except OSError:
        after=_archive_size(path)
        return {**info, "status": "cleanup_pending", "after_bytes": after,
                "recovered_bytes": max(0,info["before_bytes"]-after) if after is not None else None,
                "backup_retained": _has_copy(backup) or _has_copy(retained)}
    after = _archive_size(path)
    return {**info, "status": "completed", "after_bytes": after,
            "recovered_bytes": max(0, info["before_bytes"] - after) if after is not None else None,
            "backup_retained": False}


def backup_bytes(path):
    return sum(_archive_size(_path(path, suffix)) or 0 for suffix in MAINTENANCE_SUFFIXES)
