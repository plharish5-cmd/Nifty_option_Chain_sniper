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


def test_risk_overlay_defaults_match_baseline():
    from analyst.ema8_prototype_cfg_overlay_8510 import RISK_OVERLAY_DEFAULTS, read_risk_overlay

    assert RISK_OVERLAY_DEFAULTS["cutoff_enabled"] is False
    assert RISK_OVERLAY_DEFAULTS["cutoff_hhmm"] == ""
    assert RISK_OVERLAY_DEFAULTS["chop_box_cooldown_enabled"] is False
    assert RISK_OVERLAY_DEFAULTS["be_lock_trigger_pts"] == 0.0
    ov = read_risk_overlay({})
    assert ov["cutoff_enabled"] is False
    assert ov["chop_box_cooldown_enabled"] is False


def test_structural_ribbon_filter_blocks_tight_ema():
    from analyst.ema8_prototype_structural_ablation_8510 import (
        SessionStructuralContext,
        StructuralSpec,
        structural_entry_allowed,
    )

    spec = StructuralSpec(2, "ribbon", ribbon_min_pts=4.0)
    bar = {"ts": 1, "e4": 100.0, "e8": 99.0}
    ctx = SessionStructuralContext(bars=[bar], df_15m=__import__("pandas").DataFrame(), day_to_1m={}, adx_by_ts={1: 30.0}, h1_closed=[])
    assert structural_entry_allowed(spec, is_long=True, bar=bar, ctx=ctx, session_losses=0) is False
    bar2 = {"ts": 1, "e4": 100.0, "e8": 95.0}
    assert structural_entry_allowed(spec, is_long=True, bar=bar2, ctx=ctx, session_losses=0) is True


def test_last_1y_chunker_max_85_days():
    from analyst.ema8_prototype_spot_1y_8510 import (
        DHAN_CHUNK_MAX_DAYS,
        chunk_calendar_ranges,
        last_1y_window,
    )

    fd, td = last_1y_window()
    assert fd == "2025-12-09"
    assert td == "2026-12-08"
    chunks = chunk_calendar_ranges(fd, td, max_span_days=DHAN_CHUNK_MAX_DAYS)
    assert len(chunks) >= 4
    for c_from, c_to in chunks:
        span = (
            __import__("datetime").date.fromisoformat(c_to)
            - __import__("datetime").date.fromisoformat(c_from)
        ).days + 1
        assert span <= DHAN_CHUNK_MAX_DAYS


def test_last_1y_cli_resolve_days():
    from types import SimpleNamespace

    from scripts.replay_ema8_prototype_15m_spot import resolve_replay_days

    args = SimpleNamespace(last_1y=True, dates=None, from_date=None, to_date=None)
    days = resolve_replay_days(args)
    assert days[0] == "2025-12-09"
    assert days[-1] == "2026-12-08"
    assert len(days) == 365


def test_replay_cli_parse_date_list():
    from scripts.replay_ema8_prototype_15m_spot import dates_inclusive, parse_date_list

    assert parse_date_list(["2026-11-02,2026-11-03", "2026-11-04"]) == (
        "2026-11-02",
        "2026-11-03",
        "2026-11-04",
    )
    assert dates_inclusive("2026-11-02", "2026-11-04") == (
        "2026-11-02",
        "2026-11-03",
        "2026-11-04",
    )


def test_entry_cutoff_1430_blocks_late_entries():
    from analyst.ema8_prototype_risk_regime_8510 import entry_cutoff_blocks

    ov = {"cutoff_enabled": True, "cutoff_hhmm": "14:30"}
    assert entry_cutoff_blocks("14:29", ov) is False
    assert entry_cutoff_blocks("14:30", ov) is True
    assert entry_cutoff_blocks("15:00:30", ov) is True


def test_chop_box_cooldown_two_losses_tight_ema():
    from analyst.ema8_prototype_risk_regime_8510 import ChopBoxTracker

    t = ChopBoxTracker()
    t.on_session_day("2026-12-03")
    t.on_trade_closed(-10, 25700.0, enabled=True, range_pts=15.0)
    t.on_trade_closed(-8, 25705.0, enabled=True, range_pts=15.0)
    assert t.blocks_entry(25708.0, enabled=True, range_pts=15.0) is True
    assert t.blocks_entry(25725.0, enabled=True, range_pts=15.0) is False


def test_be_lock_effective_stop_long():
    from analyst.ema8_prototype_risk_regime_8510 import effective_stop_spot

    ov = {"be_lock_trigger_pts": 25.0, "be_lock_offset_pts": 3.0}
    stop = effective_stop_spot(is_long=True, entry_spot=100.0, sl_pts=40.0, mfe_pts=26.0, overlay=ov)
    assert stop == 103.0
    stop0 = effective_stop_spot(is_long=True, entry_spot=100.0, sl_pts=40.0, mfe_pts=10.0, overlay=ov)
    assert stop0 == 60.0


def test_be_lock_intrabar_1m_exit():
    import pandas as pd

    from analyst.prototype_spot_exit_sim_8510 import simulate_prototype_spot_exit

    entry_spot = 100.0
    entry_ts = 1_700_000_000
    bars = [{"day": "2026-12-03", "hm": "10:00", "ts": entry_ts}]
    day_1m = pd.DataFrame(
        [
            {
                "ts": entry_ts + 60,
                "hm": "10:01",
                "day": "2026-12-03",
                "open": 126.0,
                "high": 127.0,
                "low": 102.5,
                "close": 103.0,
            },
        ]
    )
    res = simulate_prototype_spot_exit(
        bars,
        0,
        entry_spot,
        is_long=True,
        sl_pts=40.0,
        tgt_pts=40.0,
        exit_on_opposite_close=False,
        day_1m=day_1m,
        entry_ts=entry_ts,
        be_lock_trigger_pts=25.0,
        be_lock_offset_pts=3.0,
    )
    assert res.get("exit_reason") == "BE_LOCK_HIT"
    assert float(res.get("st_pnl_pts")) == 3.0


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