"""Ledger IMMEDIATE writes with busy retry."""
from __future__ import annotations

import sqlite3

from analyst.ledger_state_write_8510 import persist_ledger_write


def test_persist_ledger_write_immediate(tmp_path):
    db = tmp_path / "ledger.sqlite3"

    def _write(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT OR REPLACE INTO kv (k,v) VALUES ('x','1')")

    persist_ledger_write(str(db), _write)
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT v FROM kv WHERE k='x'").fetchone()
    assert row and row[0] == "1"