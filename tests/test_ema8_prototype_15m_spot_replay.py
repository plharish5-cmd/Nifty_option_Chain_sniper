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


DEC_WINDOW = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]


def test_spot_replay_api_fixed_40_dec_window():
    market = ROOT / "ict_smc_app/backend/data/ict_smc.sqlite3"
    if not market.exists():
        return
    from analyst.ema8_prototype_spot_replay_api_8510 import execute_ema8_prototype_spot_replay_api

    res = execute_ema8_prototype_spot_replay_api(
        dates=DEC_WINDOW,
        mode="fixed_40",
        source="local",
        market_db=market,
        compare_dhan=False,
    )
    assert res.get("ok") is True
    assert len(res.get("trades") or []) == 26
    assert abs(float(res["aggregate"]["net_pts"]) - 123.65) < 0.01


def test_post_api_replay_ema8_prototype_spot():
    """POST /api/replay/ema8_prototype_spot body → run_ema8_prototype_spot_replay_request."""
    market = ROOT / "ict_smc_app/backend/data/ict_smc.sqlite3"
    if not market.exists():
        return
    from analyst.ema8_prototype_spot_replay_api_8510 import run_ema8_prototype_spot_replay_request

    data = run_ema8_prototype_spot_replay_request(
        {"dates": DEC_WINDOW, "mode": "fixed_40", "source": "local"}
    )
    assert data.get("ok") is True
    assert len(data.get("trades") or []) == 26
    assert abs(float(data["aggregate"]["net_pts"]) - 123.65) < 0.01

    try:
        import asyncio

        from fastapi import Body, FastAPI
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
    except ImportError:
        return

    mini = FastAPI()

    @mini.post("/api/replay/ema8_prototype_spot")
    async def _route(body: dict = Body(default_factory=dict)):
        res = await asyncio.to_thread(run_ema8_prototype_spot_replay_request, body or {})
        return JSONResponse(content=res)

    r = TestClient(mini).post(
        "/api/replay/ema8_prototype_spot",
        json={"dates": DEC_WINDOW, "mode": "fixed_40", "source": "local"},
    )
    assert r.status_code == 200, r.text
    wire = r.json()
    assert wire.get("ok") is True
    assert len(wire.get("trades") or []) == 26