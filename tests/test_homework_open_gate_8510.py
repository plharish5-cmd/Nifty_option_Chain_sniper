"""Homework lane max-one open position gate."""
from __future__ import annotations

import sqlite3

from analyst.homework_open_gate_8510 import homework_entry_blocked, is_homework_strategy


def _mk_ledger(path, *, rows):
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE positions (
                position_id TEXT PRIMARY KEY, status TEXT, strategy_id TEXT, strategy_setup TEXT
            )
            """
        )
        for r in rows:
            conn.execute(
                "INSERT INTO positions VALUES (?,?,?,?)",
                (r["id"], r["status"], r.get("sid"), r.get("setup")),
            )
        conn.commit()


def test_homework_strategy_detection():
    assert is_homework_strategy("H1_8EMA_SUPPORT_LONG")
    assert is_homework_strategy("PA_SR_LONG")
    assert not is_homework_strategy("EMA8_PROTOTYPE")


def test_homework_blocked_when_open(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    _mk_ledger(
        db,
        rows=[
            {
                "id": "P1",
                "status": "OPEN",
                "sid": None,
                "setup": "1H 8-EMA Support + 15m PA (Homework)",
            },
        ],
    )
    blocked, why = homework_entry_blocked(db, "PA_SR_LONG", {"setup_name": "PA @ S/R"})
    assert blocked
    assert "HOMEWORK" in why