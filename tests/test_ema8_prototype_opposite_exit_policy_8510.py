"""15m EMA8 Prototype: opt-in hold through opposite 8-EMA close (caller policy layer)."""
from __future__ import annotations

import copy

import pytest

from analyst.ema8_prototype_8510 import note_prototype_exit
from analyst.ema8_prototype_opposite_exit_policy_8510 import (
    apply_hold_fixed_sl_after_evaluate,
    exit_on_opposite_8ema_close_enabled,
    is_opposite_8ema_square_off,
    normalize_sl_pts_for_save,
    prototype_lane_cfg,
    should_suppress_opposite_square_off,
    snapshot_prototype_eval_state,
)
from analyst.prototype_spot_exit_sim_8510 import simulate_prototype_spot_exit


def _bar(ts, close, e8, hm="10:00", day="2026-12-21"):
    return {"ts": ts, "open": close, "high": close + 1, "low": close - 1, "close": close, "e8": e8, "hm": hm, "day": day}


def test_default_exit_on_opposite_unset_is_true():
    assert exit_on_opposite_8ema_close_enabled({}) is True
    assert exit_on_opposite_8ema_close_enabled({"ema8_prototype": {}}) is True
    assert should_suppress_opposite_square_off("OPPOSITE_8EMA_CLOSE", prototype_lane_cfg({})) is False


def test_hold_policy_restores_open_and_strips_opposite_square():
    scanner = {"ema8_prototype": {"exit_on_opposite_8ema_close": False, "sl_pts": 20, "target_pts": 40}}
    proto_state = {
        "open": {"direction": "LONG", "position_id": "P1"},
        "arm": {"direction": "LONG", "cross_bar_open_ts": 1, "away_seen": True},
    }
    snap = snapshot_prototype_eval_state(proto_state)
    proto_state.pop("open")
    proto_state["arm"] = {"direction": "SHORT", "cross_bar_open_ts": 2}
    proto_st = {
        "actions": [
            {"type": "SQUARE_OFF", "reason": "OPPOSITE_8EMA_CLOSE", "direction": "LONG"},
            {"type": "ARM", "direction": "SHORT"},
        ],
        "state": "SCANNING",
    }
    opp_sig = [{"strategy_id": "EMA8_PROTOTYPE_SHORT", "direction": "SHORT"}]
    sigs, st = apply_hold_fixed_sl_after_evaluate(scanner, proto_state, proto_st, opp_sig, snap, backend=None)
    assert proto_state.get("open", {}).get("direction") == "LONG"
    assert proto_state.get("arm", {}).get("direction") == "LONG"
    assert sigs == []
    assert st["phase"] == "HOLDING_FIXED_SL"
    assert not any(is_opposite_8ema_square_off(a) for a in st["actions"])


def test_sim_sl_20_ignores_opposite_close_exits_at_sl():
    entry = 26000.0
    bars = [
        _bar(1000, 26000, 26010, hm="09:45"),
        _bar(1900, 25975, 25990, hm="10:00"),  # opposite close vs e8 for long
        _bar(2800, 25970, 25985, hm="10:15"),
    ]
    res = simulate_prototype_spot_exit(
        bars,
        start_idx=0,
        entry_spot=entry,
        is_long=True,
        sl_pts=20,
        tgt_pts=40,
        exit_on_opposite_close=False,
        trail_after_target=False,
    )
    assert res["exit_reason"] != "OPPOSITE_8EMA_CLOSE"
    assert res["exit_reason"] == "SL_HIT" or res["exit_reason"] == "SPOT_SL_HIT"
    assert abs(res["exit_spot"] - (entry - 20)) < 0.05


def test_sim_sl_40_holds_past_18pt_adverse_opposite_bar():
    entry = 26000.0
    bars = [
        _bar(1000, 26000, 26010, hm="09:45"),
        _bar(1900, 25982, 25995, hm="10:00"),  # -18 vs entry, opposite vs e8
        _bar(2800, 25955, 25970, hm="10:15"),  # hits -40 SL on 15m walk fallback
    ]
    res = simulate_prototype_spot_exit(
        bars,
        start_idx=0,
        entry_spot=entry,
        is_long=True,
        sl_pts=40,
        tgt_pts=40,
        exit_on_opposite_close=False,
        trail_after_target=False,
    )
    assert res["exit_reason"] != "OPPOSITE_8EMA_CLOSE"
    assert res["st_pnl_pts"] == pytest.approx(-40.0, abs=0.5)


def test_default_sim_still_exits_opposite_close():
    entry = 26000.0
    bars = [
        _bar(1000, 26000, 26010, hm="09:45"),
        _bar(1900, 25975, 25990, hm="10:00"),
    ]
    res = simulate_prototype_spot_exit(
        bars,
        start_idx=0,
        entry_spot=entry,
        is_long=True,
        sl_pts=40,
        tgt_pts=40,
        exit_on_opposite_close=True,
        trail_after_target=False,
    )
    assert res["exit_reason"] == "OPPOSITE_8EMA_CLOSE"


def test_post_exit_reentry_after_held_target_uses_existing_rules():
    cfg = {"reentry_same_side": True, "reentry_after_stop_loss": False}
    state = {
        "arm": {"direction": "LONG", "away_seen": False},
    }
    assert note_prototype_exit(state, cfg, "LONG", "SPOT_TARGET_HIT") is False
    assert state["arm"]["direction"] == "LONG"

    state2 = {"arm": {"direction": "LONG"}}
    assert note_prototype_exit(state2, cfg, "LONG", "SPOT_SL_HIT") is True
    assert "arm" not in state2
    assert state2.get("sl_blocked_side") == "LONG"


def test_sl_pts_validation():
    assert normalize_sl_pts_for_save(40) == 40.0
    assert normalize_sl_pts_for_save("20") == 20.0
    with pytest.raises(ValueError):
        normalize_sl_pts_for_save(25)