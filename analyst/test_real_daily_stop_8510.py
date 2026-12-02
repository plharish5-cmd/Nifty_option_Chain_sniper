"""Independent per-strategy daily real-money profit/SL stops (paper unaffected)."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from analyst import real_daily_stop_8510 as rds
from analyst.terminal8510_backend import QuantTerminalBackend

IST = ZoneInfo("Asia/Kolkata")


def _today_exit() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _mk_ledger(tmp_path: Path, rows: list) -> str:
    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE positions (
                position_id TEXT PRIMARY KEY, strategy_id TEXT, symbol TEXT,
                entry_price REAL, exit_price REAL, spot_entry REAL, spot_exit REAL,
                exit_time TEXT, status TEXT, live_filled INTEGER
            )
            """
        )
        for r in rows:
            conn.execute(
                """
                INSERT INTO positions (
                    position_id, strategy_id, symbol, entry_price, exit_price,
                    spot_entry, spot_exit, exit_time, status, live_filled
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    r["position_id"],
                    r["strategy_id"],
                    r.get("symbol", "NIFTY CE"),
                    r["entry_price"],
                    r["exit_price"],
                    r.get("spot_entry", 0.0),
                    r.get("spot_exit", 0.0),
                    r["exit_time"],
                    "CLOSED",
                    r.get("live_filled", 1),
                ),
            )
    return str(db)


def _backend(tmp_path: Path, scanner_cfg: dict, ledger_db: str) -> QuantTerminalBackend:
    b = object.__new__(QuantTerminalBackend)
    b.scanner_cfg = scanner_cfg
    b.ledger_db = ledger_db
    return b


def test_four_strategies_halt_independently(tmp_path):
    day = _today_exit()
    ledger = _mk_ledger(
        tmp_path,
        [
            {
                "position_id": "p1",
                "strategy_id": "EMA8_PROTOTYPE_LONG",
                "entry_price": 100.0,
                "exit_price": 145.0,
                "spot_entry": 25800.0,
                "spot_exit": 25845.0,
                "exit_time": day,
            },
        ],
    )
    cfg = {
        "ema8_prototype": {
            "real_profit_stop_enabled": True,
            "real_profit_stop_pts": 40,
            "real_loss_stop_enabled": False,
            "real_loss_stop_pts": 40,
        },
        "ema8_prototype_1hr": {"real_profit_stop_enabled": False},
        "reversal": {"real_profit_stop_enabled": False},
        "flagship_1h_pa": {"real_profit_stop_enabled": False},
    }
    b = _backend(tmp_path, cfg, ledger)
    assert rds.real_money_is_halted(b, "EMA8_PROTOTYPE_LONG")[0] is True
    assert rds.real_money_is_halted(b, "EMA8_PROTOTYPE_1HR_LONG")[0] is False
    assert rds.real_money_is_halted(b, "CROSSOVER_LONG")[0] is False
    assert rds.real_money_is_halted(b, "H1_FLAGSHIP_LONG")[0] is False


def test_spot_and_option_points_both_trigger_halt(tmp_path):
    day = _today_exit()
    ledger_opt = _mk_ledger(
        tmp_path,
        [
            {
                "position_id": "o1",
                "strategy_id": "CROSSOVER_LONG",
                "entry_price": 50.0,
                "exit_price": 95.0,
                "spot_entry": 25800.0,
                "spot_exit": 25810.0,
                "exit_time": day,
            },
        ],
    )
    cfg = {
        "reversal": {
            "real_profit_stop_enabled": True,
            "real_profit_stop_pts": 40,
        }
    }
    b = _backend(tmp_path, cfg, ledger_opt)
    halted, _, _ = rds.real_money_is_halted(b, "CROSSOVER_LONG")
    assert halted is True

    spot_dir = tmp_path / "spotcase"
    spot_dir.mkdir(parents=True, exist_ok=True)
    ledger_spot = _mk_ledger(
        spot_dir,
        [
            {
                "position_id": "s1",
                "strategy_id": "CROSSOVER_LONG",
                "entry_price": 50.0,
                "exit_price": 55.0,
                "spot_entry": 25800.0,
                "spot_exit": 25850.0,
                "exit_time": day,
            },
        ],
    )
    b2 = _backend(spot_dir, cfg, ledger_spot)
    halted2, _, _ = rds.real_money_is_halted(b2, "CROSSOVER_LONG")
    assert halted2 is True


def test_paper_trades_ignored_for_halt_sum(tmp_path):
    day = _today_exit()
    ledger = _mk_ledger(
        tmp_path,
        [
            {
                "position_id": "paper1",
                "strategy_id": "EMA8_PROTOTYPE_LONG",
                "entry_price": 100.0,
                "exit_price": 200.0,
                "spot_entry": 25800.0,
                "spot_exit": 25900.0,
                "exit_time": day,
                "live_filled": 0,
            },
        ],
    )
    cfg = {
        "ema8_prototype": {
            "real_profit_stop_enabled": True,
            "real_profit_stop_pts": 40,
        }
    }
    b = _backend(tmp_path, cfg, ledger)
    assert rds.real_money_is_halted(b, "EMA8_PROTOTYPE_LONG")[0] is False


@pytest.mark.parametrize("pts", [40, 50, 60, 70, 80, 100])
def test_config_persists_via_apply_and_telemetry_keys(pts):
    block: dict = {}
    rds.apply_real_stop_updates(
        block,
        {
            "real_profit_stop_enabled": True,
            "real_profit_stop_pts": pts,
            "real_loss_stop_enabled": True,
            "real_loss_stop_pts": pts,
        },
    )
    assert block["real_profit_stop_pts"] == pts
    assert block["real_loss_stop_pts"] == pts
    assert block["real_profit_stop_enabled"] is True
    merged = rds.merge_real_stop_cfg(block)
    assert merged["real_profit_stop_pts"] == pts


def test_live_halted_downgrades_to_paper_without_reject(tmp_path):
    from analyst.test_lane_live_isolation_8510 import _live_armed_backend

    b = _live_armed_backend(tmp_path)
    b.scanner_cfg["ema8_prototype"] = {
        "execution_mode": "LIVE_ALLOWED",
        "live_trade_enabled": True,
        "real_profit_stop_enabled": True,
        "real_profit_stop_pts": 40,
    }
    day = _today_exit()
    with sqlite3.connect(b.ledger_db) as conn:
        conn.execute(
            """
            INSERT INTO positions (
                position_id, strategy_id, symbol, entry_price, exit_price,
                spot_entry, spot_exit, exit_time, status, live_filled
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                "h1",
                "EMA8_PROTOTYPE_LONG",
                "NIFTY CE",
                100.0,
                150.0,
                25800.0,
                25850.0,
                day,
                "CLOSED",
                1,
            ),
        )

    contract = {
        "symbol": "NIFTY 01 DEC 25800 CALL",
        "security_id": "12345",
        "lot_size": 65,
        "ltp": 238.3,
        "opt_type": "CE",
        "expiry": "2025-12-01",
        "strike": 25800,
        "delta": 0.5,
    }

    async def run():
        return await b.execute_order_with_chaser(
            contract=contract,
            side="BUY",
            strategy_name="Prototype",
            strategy_id="EMA8_PROTOTYPE_LONG",
            target_pts=15.0,
            sl_pts=15.0,
            is_algo_trade=True,
        )

    asyncio.run(run())
    b.broker.place_order.assert_not_called()


@pytest.mark.parametrize("bucket", ["ema8_prototype", "ema8_prototype_1hr", "flagship", "reversal"])
def test_update_real_daily_stop_config_accepts_payload(tmp_path, bucket):
    from analyst.real_daily_stop_8510 import BUCKET_CFG_KEY

    b = object.__new__(QuantTerminalBackend)
    b.scanner_cfg = {v: {} for v in BUCKET_CFG_KEY.values()}
    b.cfg = {"scanner": b.scanner_cfg}
    b.config_path = tmp_path / "terminal8510_config.json"
    b.config_path.write_text("{}", encoding="utf-8")
    b.ledger_db = str(tmp_path / "ledger.sqlite3")
    b._sync_ema8_prototype_desk_status = lambda: None
    b._sync_reversal_crossover_desk_status = lambda: None
    b.strategy_status = {}

    payload = {
        "real_profit_stop_enabled": True,
        "real_profit_stop_pts": 50,
        "real_loss_stop_enabled": True,
        "real_loss_stop_pts": 60,
    }
    out = b.update_real_daily_stop_config(bucket, payload)
    assert out.get("ok") is True
    assert out["real_profit_stop_pts"] == 50
    assert out["real_loss_stop_enabled"] is True