"""SQLite persistence, rolling retention and migration of legacy readings."""

import datetime as dt
import logging
import pickle
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .energy import MAX_GAP, integrate

logger = logging.getLogger("uvicorn.error")
DAY = 24 * 3600
RETENTION_YEARS = 5
Reading = tuple[int, int]  # Unix timestamp and power in watts


def retention_cutoff(now: int) -> int:
    """Subtract five UTC calendar years, mapping a leap day to February 28."""
    stamp = dt.datetime.fromtimestamp(now, dt.UTC)
    year = stamp.year - RETENTION_YEARS
    if stamp.month == 2 and stamp.day == 29:
        stamp = stamp.replace(day=28)
    return int(stamp.replace(year=year).timestamp())


class LegacyReader(pickle.Unpickler):
    """Only datetime construction is needed by the old readings format."""

    def find_class(self, module: str, name: str) -> type[dt.datetime]:
        """Allow datetime objects and reject other global references in legacy pickles."""
        if (module, name) == ("datetime", "datetime"):
            return dt.datetime
        raise pickle.UnpicklingError("Unexpected type in legacy readings")


def legacy_rows(path: Path, now: int) -> Iterator[Reading]:
    """Yield valid timestamp and watt pairs from the retention window in a trusted legacy file."""
    if path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Invalid legacy file")
    with path.open("rb") as f:
        dates, values, *_ = LegacyReader(f).load()
    if not isinstance(dates, list) or not isinstance(values, list):
        raise ValueError("Invalid legacy records")
    cutoff = retention_cutoff(now)
    for date, watts in zip(dates, values):
        if type(date) is dt.datetime and type(watts) is int and 0 <= watts < 10**9:
            timestamp = int(date.timestamp())
            if cutoff < timestamp <= now:
                yield timestamp, watts


def open_database(path: Path) -> sqlite3.Connection:
    """Initialize SQLite, migrate legacy data once and remove expired samples."""
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA wal_autocheckpoint=256")
    db.execute("PRAGMA journal_size_limit=1048576")
    db.execute(
        "CREATE TABLE IF NOT EXISTS readings (ts INTEGER PRIMARY KEY, watts INTEGER NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily_energy (start INTEGER PRIMARY KEY, "
        "end INTEGER NOT NULL, kwh REAL NOT NULL, covered INTEGER NOT NULL)"
    )
    now = int(time.time())
    cutoff = retention_cutoff(now)
    with db:
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            legacy = path.with_suffix(".pkl")
            if legacy.exists():
                try:
                    db.executemany(
                        "INSERT OR IGNORE INTO readings VALUES (?, ?)", legacy_rows(legacy, now)
                    )
                except EOFError, ValueError, TypeError, OverflowError, pickle.UnpicklingError:
                    logger.exception("Could not import legacy readings")
            db.execute("PRAGMA user_version=1")
        db.execute("DELETE FROM readings WHERE ts <= ?", (cutoff,))
        db.execute("DELETE FROM daily_energy WHERE start <= ?", (cutoff + MAX_GAP,))
    return db


class Readings:
    """One connection shared by the collector and FastAPI worker threads."""

    def __init__(self, path: Path) -> None:
        """Open the store and initialize its lock and cache revision."""
        self._db = open_database(path)
        self._lock = threading.Lock()
        self._revision = 0

    def close(self) -> None:
        """Close the SQLite connection after any in-flight database operation finishes."""
        with self._lock:
            self._db.close()

    def record(self, timestamp: int, watts: int | None) -> None:
        """Save watts at a Unix timestamp and expire readings outside the retention window.

        A missing reading runs cleanup only. Advance the cache revision after
        a committed insertion, replacement or deletion.
        """
        cutoff = retention_cutoff(timestamp)
        with self._lock:
            with self._db:
                self._db.execute("DELETE FROM daily_energy WHERE start <= ?", (cutoff + MAX_GAP,))
                removed = self._db.execute(
                    "DELETE FROM readings WHERE ts <= ?", (cutoff,)
                )
                if watts is not None:
                    # Include the adjacent day for segments crossing local midnight.
                    self._db.execute(
                        "DELETE FROM daily_energy WHERE start BETWEEN ? AND ? AND end > ?",
                        (timestamp - 2 * DAY, timestamp + MAX_GAP, timestamp - MAX_GAP),
                    )
                    self._db.execute(
                        "INSERT OR REPLACE INTO readings VALUES (?, ?)", (timestamp, watts)
                    )
            if watts is not None or removed.rowcount:
                self._revision += 1

    def earliest(self, cutoff: int, now: int) -> int:
        """Skip dates that predate the first retained reading."""
        with self._lock:
            row = self._db.execute(
                "SELECT ts FROM readings WHERE ts > ? ORDER BY ts LIMIT 1", (cutoff,)
            ).fetchone()
            return min(now, int(row[0])) if row else now

    def snapshot(self) -> tuple[int, Reading | None]:
        """Return a cache revision and its latest reading in one operation."""
        with self._lock:
            latest = self._db.execute(
                "SELECT ts, watts FROM readings ORDER BY ts DESC LIMIT 1"
            ).fetchone()
            return self._revision, latest

    def between(self, start: int, end: int) -> list[Reading]:
        """Return readings from start (inclusive) to end (exclusive)."""
        with self._lock:
            return self._db.execute(
                "SELECT ts, watts FROM readings WHERE ts >= ? AND ts < ? ORDER BY ts",
                (start, end),
            ).fetchall()

    def quarter_hours(self, start: int, end: int) -> list[tuple[int, float]]:
        """Average one day's readings by quarter hour, releasing the lock between days."""
        with self._lock:
            return self._db.execute(
                "SELECT (ts / 900) * 900, AVG(watts) FROM readings "
                "WHERE ts >= ? AND ts < ? GROUP BY ts / 900", (start, end)
            ).fetchall()

    def recent(self, hours: int, end: int | None = None) -> list[Reading]:
        """Read the requested hours through end (Unix seconds), defaulting to the latest sample."""
        if end is None:
            _, last = self.snapshot()
            if not last:
                return []
            end = last[0]
        return self.between(end - hours * 3600 + 1, end + 1)

    def day_total(self, start: int, end: int, cutoff: int, now: int) -> tuple[float, int]:
        """Cache complete days only. Read one day at a time to bound memory and lock time."""
        with self._lock:
            cacheable = start - MAX_GAP > cutoff and end + MAX_GAP <= now
            if cacheable:
                cached = self._db.execute(
                    "SELECT kwh, covered FROM daily_energy WHERE start = ? AND end = ?",
                    (start, end),
                ).fetchone()
                if cached:
                    return cached[0], cached[1]
            rows = self._db.execute(
                "SELECT ts, watts FROM readings WHERE ts >= ? AND ts < ? ORDER BY ts",
                (max(cutoff + 1, start - MAX_GAP), min(now + 1, end + MAX_GAP)),
            ).fetchall()
            kwh, covered = integrate(rows, start, end)
            if cacheable:
                with self._db:
                    self._db.execute(
                        "INSERT OR REPLACE INTO daily_energy VALUES (?, ?, ?, ?)",
                        (start, end, kwh, covered),
                    )
            return kwh, covered
