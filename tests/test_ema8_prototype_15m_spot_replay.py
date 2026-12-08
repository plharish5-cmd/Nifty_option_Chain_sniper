"""Spot-only 15m EMA8 prototype replay script tests (no live Dhan/options)."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analyst.ema8_prototype_spot_replay_8510 import (  # noqa: E402
    CONFIG_A,
    CONFIG_B,
    EOD_HM,
    scoreboard,
)


def test_configs_arm_and_trailing():
    a = CONFIG_A.to_proto_block()
    b = CONFIG_B.to_proto_block()
    assert a["arm_mode"] == "any_close"
    assert b["arm_mode"] == "any_close"
    assert a["square_off_time"] == EOD_HM
    assert b["square_off_time"] == EOD_HM
    assert a["trail_after_target_enabled"] is False
    assert b["trail_after_target_enabled"] is True
    assert b["trailing_mode"] == "candle_trail"


def test_scoreboard_drawdown():
    sb = scoreboard(
        [
            {"spot_pts": 40},
            {"spot_pts": -20},
            {"spot_pts": 10},
        ]
    )
    assert sb["trades"] == 3
    assert sb["wins"] == 2
    assert sb["losses"] == 1
    assert sb["max_drawdown_pts"] == 20.0


def test_cli_main_smoke_if_market_db():
    market = ROOT / "ict_smc_app/backend/data/ict_smc.sqlite3"
    if not market.exists():
        return
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/replay_ema8_prototype_15m_spot.py"),
            "--no-dhan-compare",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-500:]
    out = ROOT / "data/replay_ema8_prototype_15m_dec03_08.json"
    assert out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data.get("mode") == "spot_only"
    for label in ("Fixed 40/40", "8 EMA / Candle Trail"):
        assert label in (data.get("configs") or {})