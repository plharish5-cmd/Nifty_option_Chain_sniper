"""v266 execution reliability: contract lock, spot boundary, prototype defaults."""
from __future__ import annotations

import asyncio
import time
import types
from datetime import datetime
from zoneinfo import ZoneInfo

from analyst.ema8_prototype_cfg_overlay_8510 import (
    TRAILING_FIXED_40,
    candle_trail_enabled,
    merge_ema8_prototype_desk_defaults,
)
from analyst.position_contract_lock_8510 import (
    contract_lock_fields,
    ltp_for_locked_position,
    option_premium_sanity_guard,
    position_locked_security_id,
)
from analyst.spot_boundary_8510 import in_15m_bar_boundary_window, spot_keepalive_max_age_sec

IST = ZoneInfo("Asia/Kolkata")


def test_position_locked_ltp_uses_only_locked_sid():
    p = {"locked_security_id": "99901", "security_id": "88802", "entry_price": 160.0, "current_ltp": 155.0}
    assert position_locked_security_id(p) == "99901"
    ltp, src = ltp_for_locked_position(p, {"88802": 200.0}, fallback_entry=160.0)
    assert ltp == 155.0
    assert src == "STALE_LOCKED_ONLY"
    ltp2, src2 = ltp_for_locked_position(p, {"99901": 172.5})
    assert ltp2 == 172.5
    assert src2 == "LIVE_QUOTE"


def test_contract_lock_fields_persist_strike():
    c = {"strike": 24500, "symbol": "NIFTY 24500 CE"}
    lock = contract_lock_fields(c, "12345", "NIFTY 24500 CE")
    assert lock["locked_security_id"] == "12345"
    assert lock["locked_strike"] == 24500.0


def test_15m_boundary_window():
    assert in_15m_bar_boundary_window(datetime(2026, 12, 9, 10, 14, 59, tzinfo=IST))
    assert in_15m_bar_boundary_window(datetime(2026, 12, 9, 10, 15, 3, tzinfo=IST))
    assert not in_15m_bar_boundary_window(datetime(2026, 12, 9, 10, 12, 30, tzinfo=IST))
    assert spot_keepalive_max_age_sec(datetime(2026, 12, 9, 10, 14, 59, tzinfo=IST)) == 1.0
    assert spot_keepalive_max_age_sec(datetime(2026, 12, 9, 10, 10, 0, tzinfo=IST)) == 2.5


def test_any_close_desk_default_when_unset():
    sc = {"ema8_prototype": {"enabled": True}}
    merge_ema8_prototype_desk_defaults(sc)
    assert sc["ema8_prototype"]["arm_mode"] == "any_close"
    assert sc["ema8_prototype"]["trailing_mode"] == "fixed_40"
    assert sc["ema8_prototype"]["cutoff_enabled"] is False
    assert sc["ema8_prototype"]["chop_box_cooldown_enabled"] is False
    sc2 = {"ema8_prototype": {"arm_mode": "cross_only"}}
    merge_ema8_prototype_desk_defaults(sc2)
    assert sc2["ema8_prototype"]["arm_mode"] == "cross_only"


def test_trailing_mode_fixed_disables_candle_trail():
    assert not candle_trail_enabled({"ema8_prototype": {"trailing_mode": TRAILING_FIXED_40}})


class _Inst:
    expiry = "2026-12-11"

    def get_nearest_expiry(self):
        return self.expiry

    def resolve_option(self, expiry, strike, opt):
        px = 200.0 if abs(strike - 24500) < 25 else 50.0
        return {"security_id": int(strike), "ltp": px, "strike": strike}


def test_premium_sanity_rejects_deep_divergence():
    ok, why = option_premium_sanity_guard(
        premium=80.0,
        contract={"strike": 24000, "symbol": "NIFTY 24000 CE"},
        spot=24520.0,
        inst_mgr=_Inst(),
    )
    assert ok is False
    assert "diverges" in why.lower()


def test_keepalive_boundary_uses_tighter_age(monkeypatch):
    from analyst.dhan_spot_rest_fallback_8510 import _reset_throttle_for_tests, keepalive_nifty_spot

    _reset_throttle_for_tests()
    b = types.SimpleNamespace()
    b.broker = types.SimpleNamespace(
        is_configured=lambda: True,
        base_url="https://api.dhan.co/v2",
        _headers=lambda: {},
        _ltp_cache={},
        _cache_timestamps={},
    )
    b.cached_telemetry = {
        "spot": {
            "price": 25000.0,
            "is_stale": False,
            "updated_epoch": time.time() - 1.2,
            "status": "LIVE",
        }
    }

    async def _fake_lookup(*a, **k):
        return {str(13): 25100.0}, None

    monkeypatch.setattr(
        "analyst.dhan_spot_rest_fallback_8510.entry_rest_ltp_lookup",
        _fake_lookup,
    )
    monkeypatch.setattr(
        "analyst.spot_boundary_8510.in_15m_bar_boundary_window",
        lambda now=None: True,
    )
    did = asyncio.run(keepalive_nifty_spot(b, market_open=True))
    assert did is True
    assert b.cached_telemetry["spot"]["price"] == 25100.0