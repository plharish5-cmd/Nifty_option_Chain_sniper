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


def test_connect_ledger_read_only_never_writes_journal(tmp_path):
    from analyst.ledger_sqlite_8510 import connect_ledger

    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t(x)")
        conn.commit()
    with connect_ledger(str(db), read_only=True) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
    assert str(mode).lower() in ("wal", "delete")