"""Tiny private SQLite counters for runtime observability."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path


def _connect(folder):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "metrics.sqlite", timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    db.execute(
        "CREATE TABLE IF NOT EXISTS metrics (key TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)"
    )
    return db


def increment(folder, key, amount=1):
    try:
        with closing(_connect(folder)) as db, db:
            db.execute(
                "INSERT INTO metrics(key,value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=value+excluded.value",
                (key, int(amount)),
            )
            db.commit()
    except sqlite3.Error:
        pass


def load(folder):
    path = Path(folder) / "metrics.sqlite"
    if not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            rows = db.execute("SELECT key,value FROM metrics").fetchall()
        return {key: int(value) for key, value in rows}
    except sqlite3.Error:
        return {}
