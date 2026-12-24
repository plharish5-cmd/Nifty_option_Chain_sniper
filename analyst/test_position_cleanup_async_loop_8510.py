"""Regression: EOD cleanup from a worker thread must not asyncio.run() onto another loop's Lock."""
from __future__ import annotations

import asyncio
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from analyst.terminal8510_backend import QuantTerminalBackend, fixed_exit_eod_square_off_reason  # noqa: E402
from analyst.test_live_exit_orders_8510 import FakeBroker, insert_test_position, make_test_backend  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
SEC = "54321"


def test_per_loop_position_close_lock_does_not_raise_cross_loop(tmp_path: Path) -> None:
    async def _run() -> None:
        b = make_test_backend(tmp_path, FakeBroker(configured=True))
        pos = insert_test_position(b, "POS_LOCK", mode="PAPER", sl_order_id="")
        b.broker.quotes[int(SEC)] = 100.0
        # Prime lock on the main test loop (simulates an earlier close task).
        b._position_close_lock("POS_LOCK")

        async def _thread_close() -> None:
            await b._close_position_with_broker(pos, "EOD_SQUARE_OFF_15:20", spot_exit=25200.0)

        await asyncio.to_thread(asyncio.run, _thread_close())

    asyncio.run(_run())


def test_cleanup_from_thread_schedules_on_desk_loop(tmp_path: Path) -> None:
    async def _desk() -> None:
        broker = FakeBroker(configured=True)
        broker.quotes[int(SEC)] = 110.0
        b = make_test_backend(tmp_path, broker)
        b._desk_async_loop = asyncio.get_running_loop()
        insert_test_position(
            b,
            "POS_EOD",
            mode="PAPER",
            sl_order_id="",
            strategy_id="PA_SR_LONG",
        )
        eod_dt = datetime(2026, 12, 24, 15, 21, 0, tzinfo=IST)
        prior_lock = b._position_close_lock("POS_EOD")

        closed = await asyncio.to_thread(b.check_open_position_cleanup, eod_dt)
        assert closed, "cleanup should initiate square-off at 15:21"
        await asyncio.sleep(0.25)
        with sqlite3.connect(b.ledger_db) as conn:
            st = conn.execute(
                "SELECT status FROM positions WHERE position_id=?",
                ("POS_EOD",),
            ).fetchone()[0]
        assert st == "CLOSED"
        assert prior_lock is b._position_close_lock("POS_EOD")

    asyncio.run(_desk())


def test_fixed_exit_eod_reason_helper(tmp_path: Path) -> None:
    b = make_test_backend(tmp_path, FakeBroker(configured=True))
    after = datetime(2026, 12, 24, 15, 25, 0, tzinfo=IST)
    before = datetime(2026, 12, 24, 15, 19, 0, tzinfo=IST)
    pos = {"strategy_id": "DESK8600_TICKET_SHORT"}
    assert fixed_exit_eod_square_off_reason(b, pos, after) == "EOD_SQUARE_OFF_15:20"
    assert fixed_exit_eod_square_off_reason(b, pos, before) is None