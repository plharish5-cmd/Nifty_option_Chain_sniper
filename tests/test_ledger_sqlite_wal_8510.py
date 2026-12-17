"""Ledger SQLite WAL pragmas on init."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from analyst.ledger_sqlite_8510 import apply_ledger_pragmas


def test_apply_ledger_pragmas_wal(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        apply_ledger_pragmas(conn)
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"