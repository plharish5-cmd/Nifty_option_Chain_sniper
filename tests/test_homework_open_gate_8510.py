"""Homework lane max-one open position gate."""
from __future__ import annotations

import sqlite3
import threading

from analyst.homework_open_gate_8510 import (
    ensure_homework_ledger_tables,
    homework_entry_blocked,
    is_homework_strategy,
    release_homework_entry_lease,
    try_acquire_homework_entry_slot,
)


def _mk_ledger(path, *, rows):
    with sqlite3.connect(path) as conn:
        ensure_homework_ledger_tables(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS positions (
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
                "sid": "H1_8EMA_SUPPORT_LONG",
                "setup": "1H 8-EMA Support + 15m PA (Homework)",
            },
        ],
    )
    blocked, why = homework_entry_blocked(db, "PA_SR_LONG", {"setup_name": "PA @ S/R"})
    assert blocked
    assert "HOMEWORK" in why


def test_pa_sr_blocked_while_h1_exit_pending(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    _mk_ledger(
        db,
        rows=[
            {
                "id": "P1",
                "status": "EXIT_PENDING",
                "sid": "H1_8EMA_SUPPORT_LONG",
                "setup": "1H 8-EMA Support + 15m PA (Homework)",
            },
        ],
    )
    blocked, _ = homework_entry_blocked(db, "PA_SR_SHORT", {"setup_name": "PA @ S/R"})
    assert blocked


def test_h1_blocked_while_h1_open_until_closed(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    _mk_ledger(
        db,
        rows=[
            {
                "id": "P1",
                "status": "OPEN",
                "sid": "H1_8EMA_RESIST_SHORT",
                "setup": "1H 8-EMA Reject + 15m PA (Homework)",
            },
        ],
    )
    blocked, why = homework_entry_blocked(db, "H1_8EMA_SUPPORT_LONG", {})
    assert blocked
    assert "HOMEWORK_MAX_OPEN" in why


def test_atomic_slot_blocks_second_acquire(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    _mk_ledger(db, rows=[])
    ok1, lease1 = try_acquire_homework_entry_slot(db, "H1_8EMA_SUPPORT_LONG", {})
    assert ok1 and lease1
    ok2, why2 = try_acquire_homework_entry_slot(db, "PA_SR_LONG", {"setup_name": "PA @ S/R"})
    assert not ok2
    assert "HOMEWORK_MAX_OPEN" in str(why2)
    release_homework_entry_lease(db, lease1)
    ok3, lease3 = try_acquire_homework_entry_slot(db, "PA_SR_LONG", {"setup_name": "PA @ S/R"})
    assert ok3 and lease3
    release_homework_entry_lease(db, lease3)


def test_lease_blocks_race_while_open_position(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    _mk_ledger(
        db,
        rows=[
            {
                "id": "P1",
                "status": "OPEN",
                "sid": "H1_8EMA_SUPPORT_LONG",
                "setup": "Homework",
            },
        ],
    )
    results = []

    def _try():
        ok, msg = try_acquire_homework_entry_slot(db, "PA_SR_LONG", {})
        results.append((ok, msg))

    threads = [threading.Thread(target=_try) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not any(r[0] for r in results)