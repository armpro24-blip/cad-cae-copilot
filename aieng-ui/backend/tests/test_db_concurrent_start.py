"""Two agents may start on a fresh data folder at the same moment."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from app import db


def test_simultaneous_first_starts_all_succeed(tmp_path: Path) -> None:
    starters = 8
    with ThreadPoolExecutor(starters) as pool:
        for attempt in range(30):
            path, barrier = tmp_path / str(attempt) / "aieng.db", Barrier(starters)

            def start(_: int) -> None:
                barrier.wait(timeout=10)
                db.init_db(path)

            list(pool.map(start, range(starters)))  # Raises "database is locked" on a race.
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
