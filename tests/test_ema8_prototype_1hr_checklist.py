"""Unit tests for 1HR 8 EMA Prototype 12-point checklist."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from analyst.ema8_prototype_1hr_checklist import (
    DEFAULT_CHECKLIST_CFG,
    evaluate_1hr_8ema_checklist,
    gate_signals_before_entry,
)


def _bull_b1h(n: int = 30, start: float = 25000.0, step: float = 25.0) -> pd.DataFrame:
    closes = [start + i * step for i in range(n)]
    rows = []
    for i, c in enumerate(closes):
        o = c - 5
        h = c + 15
        l = c - 20
        rows.append({"open": o, "high": h, "low": l, "close": c, "volume": 1000})
    return pd.DataFrame(rows)


def _flat_b1h(n: int = 30, px: float = 25000.0) -> pd.DataFrame:
    return pd.DataFrame(
        {"open": [px] * n, "high": [px + 2] * n, "low": [px - 2] * n, "close": [px] * n, "volume": [1000] * n}
    )


def _cfg(**kw):
    c = dict(DEFAULT_CHECKLIST_CFG)
    c.update(kw)
    return c


def test_bullish_ce_can_allow_when_structure_strong():
    b1h = _bull_b1h()
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=float(b1h["close"].iloc[-1]),
        side="CE",
        cfg=_cfg(tier2_min_pass=3),
        proto_state={"arm": {"direction": "LONG", "cross_bar_open_ts": 1_700_000_000}},
        session_day="2026-12-03",
        now_hm="11:00",
    )
    assert res["tier1_pass"] >= 4
    assert res["sl_pts"] == 100.0
    assert res["target_pts"] == 40.0
    assert res["profit_lock_pts"] == 40.0


def test_counter_trend_pe_when_ce_requested_blocks():
    b1h = _bull_b1h()
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=float(b1h["close"].iloc[-1]),
        side="PE",
        cfg=_cfg(),
        proto_state={},
        session_day="2026-12-03",
        now_hm="11:00",
    )
    assert res["allowed"] is False
    assert not res["tier1_gates"]["1_ema_direction"]["ok"]


def test_flat_slope_blocks_tier1():
    b1h = _flat_b1h()
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=25000.0,
        side="CE",
        cfg=_cfg(),
        proto_state={"arm": {"direction": "LONG", "cross_bar_open_ts": 1}},
        session_day="2026-12-03",
        now_hm="11:00",
    )
    assert not res["tier1_gates"]["2_closed_45deg_slope"]["ok"]


def test_wick_clearance_block_near_resistance():
    b1h = _bull_b1h()
    i = -2
    b1h.at[len(b1h) + i, "high"] = float(b1h["close"].iloc[i]) + 5
    b1h.at[len(b1h) + i, "open"] = float(b1h["close"].iloc[i]) - 3
    b1h.at[len(b1h) + i, "low"] = float(b1h["close"].iloc[i]) - 8
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=float(b1h["close"].iloc[-1]),
        side="CE",
        cfg=_cfg(wick_clearance_pts=40.0, tier2_min_pass=0),
        proto_state={"arm": {"direction": "LONG", "cross_bar_open_ts": 1}},
        session_day="2026-12-03",
        now_hm="11:00",
    )
    assert res["allowed"] is False or not res["tier1_gates"]["4_wick_sr_clearance"]["ok"]


def test_leg_lock_blocks_second_entry():
    b1h = _bull_b1h()
    leg = "2026-12-03:BULL:1"
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=float(b1h["close"].iloc[-1]),
        side="CE",
        cfg=_cfg(tier2_min_pass=3),
        proto_state={"arm": {"direction": "LONG", "cross_bar_open_ts": 1}, "leg_entry_counts": {leg: 1}},
        session_day="2026-12-03",
        now_hm="11:00",
    )
    assert not res["tier1_gates"]["5_first_touch_leg_lock"]["ok"]


@pytest.mark.parametrize("hm", ["14:30", "15:00"])
def test_session_cutoff_blocks_late_entries(hm):
    b1h = _bull_b1h()
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=float(b1h["close"].iloc[-1]),
        side="CE",
        cfg=_cfg(),
        proto_state={},
        session_day="2026-12-03",
        now_hm=hm,
    )
    assert not res["tier1_gates"]["6_session_cutoff"]["ok"]


def test_gate_signals_empty_when_not_allowed():
    engine = type("E", (), {"cached_telemetry": {}, "__dict__": {}})()
    b1h = _flat_b1h()
    sigs = [{"strategy_id": "EMA8_PROTOTYPE_1HR_LONG", "target_pts": 40, "sl_pts": 100}]
    out, telem = gate_signals_before_entry(
        engine,
        sigs,
        b1h,
        25000.0,
        _cfg(),
        {},
    )
    assert out == []
    assert telem.get("allowed") is False


def test_sl_and_target_defaults_exposed():
    b1h = _bull_b1h()
    res = evaluate_1hr_8ema_checklist(
        b1h=b1h,
        b15=None,
        spot=float(b1h["close"].iloc[-1]),
        side="CE",
        cfg=_cfg(target_mode="30"),
        proto_state={},
        session_day="2026-12-03",
        now_hm="10:00",
    )
    assert res["target_pts"] == 30.0
    assert res["sl_pts"] == 100.0
    assert res["profit_lock_pts"] == 40.0