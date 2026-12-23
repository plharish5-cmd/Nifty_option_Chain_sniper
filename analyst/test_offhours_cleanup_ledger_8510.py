"""Position cleanup ledger reads use connect_ledger + lock retry."""
from __future__ import annotations

import sqlite3

from analyst.ledger_sqlite_8510 import connect_ledger
from analyst.offhours_cleanup_8510 import fetch_open_positions_for_cleanup


def _seed_ledger(path):
    conn = connect_ledger(str(path))
    conn.execute(
        """
        CREATE TABLE positions (
            position_id TEXT PRIMARY KEY,
            symbol TEXT,
            status TEXT,
            mode TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO positions VALUES (?,?,?,?)",
        ("P1", "NIFTY", "OPEN", "PAPER_ONLY"),
    )
    conn.commit()
    conn.close()


def test_fetch_open_positions_for_cleanup_read_only(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    _seed_ledger(db)
    rows = fetch_open_positions_for_cleanup(db)
    assert len(rows) == 1
    assert rows[0]["position_id"] == "P1"


def test_fetch_open_positions_retries_locked_db(tmp_path, monkeypatch):
    db = tmp_path / "ledger.sqlite3"
    _seed_ledger(db)
    calls = {"n": 0}
    real_connect = connect_ledger

    def flaky_connect(path, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr("analyst.offhours_cleanup_8510.connect_ledger", flaky_connect)
    rows = fetch_open_positions_for_cleanup(db)
    assert calls["n"] == 3
    assert len(rows) == 1
    assert rows[0]["position_id"] == "P1"