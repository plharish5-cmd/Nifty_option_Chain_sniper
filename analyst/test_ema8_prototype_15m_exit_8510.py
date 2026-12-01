"""Unit tests: 15m prototype +40 lock and green-low / red-high TSL."""
from __future__ import annotations

from analyst.ema8_prototype_15m_exit_8510 import proto15m_exit_tick


def _bar(o, h, l, c, ts=100):
    return {"open": o, "high": h, "low": l, "close": c, "ts": ts}


def test_arm_profit_lock_via_spot():
    t = proto15m_exit_tick(
        is_long=True,
        entry=200,
        ltp=205,
        spot_entry=26000,
        spot_idx=26042,
        profit_40_locked=False,
        spot_40_reached=False,
        option_40_reached=False,
        spot_mfe_pts=0,
        option_mfe_pts=0,
        highest_ltp=205,
        tsl_spot=None,
        tsl_source="",
        bar=None,
        apply_bar=False,
    )
    assert t.profit_40_locked and t.spot_40_reached


def test_arm_profit_lock_via_option():
    t = proto15m_exit_tick(
        is_long=True,
        entry=200,
        ltp=245,
        spot_entry=26000,
        spot_idx=26010,
        profit_40_locked=False,
        spot_40_reached=False,
        option_40_reached=False,
        spot_mfe_pts=0,
        option_mfe_pts=0,
        highest_ltp=245,
        tsl_spot=None,
        tsl_source="",
        bar=None,
        apply_bar=False,
    )
    assert t.profit_40_locked and t.option_40_reached


def test_ce_green_low_tsl_hit():
    ent, spot_ent = 200.0, 26000.0
    bar = _bar(26050, 26080, 26055, 26070, ts=1)
    locked = proto15m_exit_tick(
        is_long=True,
        entry=ent,
        ltp=250,
        spot_entry=spot_ent,
        spot_idx=26055,
        profit_40_locked=True,
        spot_40_reached=True,
        option_40_reached=False,
        spot_mfe_pts=50,
        option_mfe_pts=0,
        highest_ltp=250,
        tsl_spot=None,
        tsl_source="",
        bar=bar,
        apply_bar=True,
    )
    assert locked.tsl_spot == 26055.0 and locked.tsl_source == "GREEN_LOW"
    hit = proto15m_exit_tick(
        is_long=True,
        entry=ent,
        ltp=240,
        spot_entry=spot_ent,
        spot_idx=26054,
        profit_40_locked=True,
        spot_40_reached=True,
        option_40_reached=False,
        spot_mfe_pts=50,
        option_mfe_pts=0,
        highest_ltp=250,
        tsl_spot=locked.tsl_spot,
        tsl_source=locked.tsl_source,
        bar=None,
        apply_bar=False,
    )
    assert hit.should_close and hit.exit_reason == "GREEN_LOW_TSL_HIT"


def test_pe_red_high_tsl_hit():
    ent, spot_ent = 200.0, 26000.0
    bar = _bar(25980, 25945, 25950, 25955, ts=2)
    locked = proto15m_exit_tick(
        is_long=False,
        entry=ent,
        ltp=250,
        spot_entry=spot_ent,
        spot_idx=25950,
        profit_40_locked=True,
        spot_40_reached=True,
        option_40_reached=False,
        spot_mfe_pts=50,
        option_mfe_pts=0,
        highest_ltp=250,
        tsl_spot=None,
        tsl_source="",
        bar=bar,
        apply_bar=True,
    )
    assert locked.tsl_spot == 25945.0
    hit = proto15m_exit_tick(
        is_long=False,
        entry=ent,
        ltp=240,
        spot_entry=spot_ent,
        spot_idx=25946,
        profit_40_locked=True,
        spot_40_reached=True,
        option_40_reached=False,
        spot_mfe_pts=50,
        option_mfe_pts=0,
        highest_ltp=250,
        tsl_spot=locked.tsl_spot,
        tsl_source=locked.tsl_source,
        bar=None,
        apply_bar=False,
    )
    assert hit.should_close and hit.exit_reason == "RED_HIGH_TSL_HIT"


def test_prelock_spot_sl():
    t = proto15m_exit_tick(
        is_long=True,
        entry=200,
        ltp=210,
        spot_entry=26000,
        spot_idx=25959,
        profit_40_locked=False,
        spot_40_reached=False,
        option_40_reached=False,
        spot_mfe_pts=0,
        option_mfe_pts=0,
        highest_ltp=210,
        tsl_spot=None,
        tsl_source="",
        bar=None,
        apply_bar=False,
    )
    assert t.exit_reason == "SPOT_SL_HIT"