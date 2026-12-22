"""History store (SQLite): manual inverter E-total readings used for calibration."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_DB_PATH = Path(".data/history.db")


class HistoryError(ValueError):
    """Raised for invalid readings."""


@dataclass(frozen=True)
class Reading:
    array: str
    taken_at: datetime  # timezone-aware
    e_total_kwh: float  # lifetime energy fed in, as shown on the inverter display


class HistoryStore:
    def __init__(self, path: Path = DEFAULT_DB_PATH):
        self._path = path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS readings ("
            " array TEXT NOT NULL, taken_at TEXT NOT NULL, e_total_kwh REAL NOT NULL,"
            " PRIMARY KEY (array, taken_at))"
        )
        return conn

    def add(self, reading: Reading) -> None:
        if reading.taken_at.tzinfo is None:
            raise HistoryError("reading time must be timezone-aware")
        if reading.e_total_kwh < 0:
            raise HistoryError("E-total cannot be negative")
        with self._connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO readings VALUES (?, ?, ?)",
                    (reading.array, reading.taken_at.isoformat(), reading.e_total_kwh),
                )
            except sqlite3.IntegrityError:
                raise HistoryError("a reading for this array and time already exists") from None

    def list(self, array: str | None = None) -> list[Reading]:
        query = "SELECT array, taken_at, e_total_kwh FROM readings"
        args: tuple = ()
        if array:
            query += " WHERE array = ?"
            args = (array,)
        with self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        readings = [Reading(a, datetime.fromisoformat(t), e) for a, t, e in rows]
        return sorted(readings, key=lambda r: (r.array, r.taken_at))
