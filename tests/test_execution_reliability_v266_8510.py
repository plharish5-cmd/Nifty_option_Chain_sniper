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


# ── PAPER EXIT_PENDING fallback chain (v266) ────────────────────────────────

def _paper_backend(tmp_path, monkeypatch):
    from analyst.test_live_exit_orders_8510 import FakeBroker, make_test_backend

    broker = FakeBroker(configured=False)
    broker._ltp_cache = {}
    b = make_test_backend(tmp_path, broker)

    async def _no_quote(*_a, **_k):
        return None, None, 0.0

    monkeypatch.setattr(
        "analyst.paper_quote_8510.executable_paper_quote",
        _no_quote,
    )
    return b, broker


def _insert_paper_pos(b, pos_id: str, **fields):
    from analyst.test_live_exit_orders_8510 import insert_test_position

    pos = insert_test_position(
        b,
        pos_id,
        mode="PAPER_ONLY",
        sec_id=str(fields.get("security_id", "88001")),
        entry_price=float(fields.get("entry_price", 240.0)),
        qty=int(fields.get("qty", 65)),
        status=str(fields.get("status", "OPEN")),
    )
    sets = []
    vals = []
    for col in (
        "locked_security_id",
        "target_price",
        "sl_price",
        "current_ltp",
        "live_filled",
    ):
        if col in fields:
            sets.append(f"{col}=?")
            vals.append(fields[col])
    if sets:
        import sqlite3

        vals.append(pos_id)
        with sqlite3.connect(b.ledger_db) as conn:
            conn.execute(
                f"UPDATE positions SET {', '.join(sets)} WHERE position_id=?",
                vals,
            )
            conn.commit()
        with sqlite3.connect(b.ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            pos = dict(conn.execute(
                "SELECT * FROM positions WHERE position_id=?", (pos_id,)
            ).fetchone())
    return pos


def _row_closed(b, pos_id: str):
    import sqlite3

    with sqlite3.connect(b.ledger_db) as conn:
        conn.row_factory = sqlite3.Row
        return dict(conn.execute(
            "SELECT * FROM positions WHERE position_id=?", (pos_id,)
        ).fetchone())


def test_paper_exit_locked_ltp_closes_without_fallback_warning(tmp_path, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.WARNING)
    b, broker = _paper_backend(tmp_path, monkeypatch)
    sid = "88001"
    broker._ltp_cache[sid] = 182.5
    pos = _insert_paper_pos(
        b,
        "PAPER_A",
        locked_security_id=sid,
        security_id=sid,
        entry_price=160.0,
        target_price=200.0,
        live_filled=0,
    )

    res = asyncio.run(b._close_position_with_broker(pos, "SPOT_TARGET_HIT", spot_exit=25040.0))

    assert res["ok"] is True
    row = _row_closed(b, "PAPER_A")
    assert row["status"] == "CLOSED"
    assert row["fallback_source"] == "locked_ltp"
    assert row["exit_price"] == 182.5
    assert "[PAPER_EXIT_FALLBACK]" not in caplog.text


def test_paper_exit_trigger_price_before_tracked_mtm(tmp_path, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.WARNING)
    b, _broker = _paper_backend(tmp_path, monkeypatch)
    pos = _insert_paper_pos(
        b,
        "PAPER_B",
        locked_security_id="99002",
        security_id="99002",
        entry_price=260.0,
        target_price=287.30,
        current_ltp=295.0,
        live_filled=0,
    )

    res = asyncio.run(b._close_position_with_broker(pos, "SPOT_TARGET_HIT", spot_exit=25040.0))

    assert res["ok"] is True
    row = _row_closed(b, "PAPER_B")
    assert row["exit_price"] == 287.30
    assert row["fallback_source"] == "trigger_price"
    assert "[PAPER_EXIT_FALLBACK]" in caplog.text


def test_paper_exit_tracked_mtm_when_no_trigger(tmp_path, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.WARNING)
    b, _broker = _paper_backend(tmp_path, monkeypatch)
    pos = _insert_paper_pos(
        b,
        "PAPER_C",
        locked_security_id="99003",
        security_id="99003",
        entry_price=240.0,
        target_price=0,
        sl_price=0,
        current_ltp=258.15,
        live_filled=0,
    )

    res = asyncio.run(b._close_position_with_broker(pos, "EOD_SQUARE_OFF", spot_exit=25000.0))

    assert res["ok"] is True
    row = _row_closed(b, "PAPER_C")
    assert row["exit_price"] == 258.15
    assert row["fallback_source"] == "tracked_mtm_ltp"
    assert "[PAPER_EXIT_FALLBACK]" in caplog.text


def test_paper_exit_entry_price_degraded_scorecard(tmp_path, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.WARNING)
    b, _broker = _paper_backend(tmp_path, monkeypatch)
    entry = 241.0
    pos = _insert_paper_pos(
        b,
        "PAPER_D",
        locked_security_id="99004",
        security_id="99004",
        entry_price=entry,
        target_price=0,
        sl_price=0,
        current_ltp=0,
        live_filled=0,
    )

    res = asyncio.run(b._close_position_with_broker(pos, "EOD_SQUARE_OFF", spot_exit=25000.0))

    assert res["ok"] is True
    row = _row_closed(b, "PAPER_D")
    assert row["exit_price"] == entry
    assert row["fallback_source"] == "entry_price"
    assert "[PAPER_EXIT_FALLBACK]" in caplog.text
    wallet = b.get_paper_wallet()
    assert wallet.get("degraded_fills") == 1


def test_live_exit_pending_sweep_after_five_seconds_unblocks(tmp_path, monkeypatch):
    import time

    from analyst.paper_exit_pending_sweep_8510 import mark_paper_exit_pending, sweep_stale_paper_exit_pending

    b, _broker = _paper_backend(tmp_path, monkeypatch)
    _insert_paper_pos(
        b,
        "PAPER_STUCK",
        locked_security_id="88002",
        security_id="88002",
        entry_price=200.0,
        target_price=240.0,
        status="EXIT_PENDING",
        live_filled=0,
    )
    mark_paper_exit_pending(b, "PAPER_STUCK")
    b._paper_exit_pending_mono["PAPER_STUCK"] = time.monotonic() - 6.0

    n = asyncio.run(sweep_stale_paper_exit_pending(b, max_age_sec=5.0))

    assert n == 1
    row = _row_closed(b, "PAPER_STUCK")
    assert row["status"] == "CLOSED"


def test_intrabar_wick_touch_even_when_snapshot_spot_away():
    from analyst.ema8_prototype_spot_replay_8510 import _wick_touch_without_spot
    from analyst.live_spot_15m_bar_8510 import LiveSpot15mBarTracker

    tol = 3.0
    e8 = 25000.0
    tracker = LiveSpot15mBarTracker()
    tracker.on_tick(25012.0)
    tracker.on_tick(25001.5)
    hi, lo = tracker.intrabar_range()
    arm = {"away_seen": True}
    wick_touch = _wick_touch_without_spot(
        bullish=True,
        e8_val=e8,
        tol=tol,
        tick_high=hi,
        tick_low=lo,
        candle_high=hi,
        candle_low=lo,
        retouch_requires_away=True,
        arm=arm,
        away_pts=tol,
    )
    assert wick_touch is True
    assert float(lo) <= e8 + tol


def test_trade_decision_audit_persists_for_export(tmp_path):
    from analyst.trade_decision_audit_8510 import read_trade_decisions, record_trade_decision
    from analyst.test_live_exit_orders_8510 import make_test_backend, FakeBroker

    b = make_test_backend(tmp_path, FakeBroker(configured=False))
    ok = record_trade_decision(
        b,
        event_type="INTRABAR_EVAL",
        reason_code="ARMED_WAIT",
        detail="armed CE waiting retouch",
        context={"armed": True},
    )
    assert ok is True
    rows = read_trade_decisions(b.ledger_db, limit=10)
    assert len(rows) >= 1
    assert rows[-1]["event_type"] == "INTRABAR_EVAL"
    assert rows[-1]["reason_code"] == "ARMED_WAIT"


def test_dhan_profile_200_23h_ahead_does_not_renew(monkeypatch):
    from datetime import datetime, timedelta

    from analyst.dhan_token_manager_8510 import ensure_dhan_token_healthy

    IST = ZoneInfo("Asia/Kolkata")
    renew_called = {"n": 0}
    valid = (datetime.now(IST) + timedelta(hours=23)).strftime("%d/%m/%Y %H:%M")

    class _Broker:
        def is_configured(self):
            return True

        def _headers(self):
            return {"access-token": "tok", "client-id": "111"}

    class _Backend:
        broker = _Broker()

        def update_credentials(self, access_token=None, **kwargs):
            renew_called["n"] += 1

    async def _profile(*_a, **_k):
        return (
            {"tokenValidity": valid, "dataPlan": "Active", "activeSegment": "EQUITY"},
            200,
            "",
        )

    async def _renew(*_a, **_k):
        renew_called["n"] += 1
        return "SHOULD_NOT_USE"

    monkeypatch.setattr("analyst.dhan_token_manager_8510._get_profile", _profile)
    monkeypatch.setattr("analyst.dhan_token_manager_8510._renew_token", _renew)

    res = asyncio.run(ensure_dhan_token_healthy(_Backend()))

    assert res["action"] == "profile_ok"
    assert renew_called["n"] == 0
    assert float(res["hours_to_expiry"]) > 4.0


def test_dhan_renew_under_4h_persists_without_attribute_error(monkeypatch, tmp_path):
    from datetime import datetime, timedelta

    from analyst.dhan_token_manager_8510 import ensure_dhan_token_healthy
    from analyst.test_live_exit_orders_8510 import FakeBroker, make_test_backend

    IST = ZoneInfo("Asia/Kolkata")
    valid = (datetime.now(IST) + timedelta(hours=2)).strftime("%d/%m/%Y %H:%M")
    b = make_test_backend(tmp_path, FakeBroker(configured=True))
    saved: list = []

    def _capture(access_token=None, **kwargs):
        if access_token:
            saved.append(access_token)
        return {"ok": True}

    b.broker.update_credentials = _capture  # type: ignore[method-assign]

    async def _profile(*_a, **_k):
        return ({"tokenValidity": valid, "dataPlan": "Active"}, 200, "")

    async def _renew(*_a, **_k):
        return "ROTATED_ACCESS_TOKEN_XYZ"

    monkeypatch.setattr("analyst.dhan_token_manager_8510._get_profile", _profile)
    monkeypatch.setattr("analyst.dhan_token_manager_8510._renew_token", _renew)

    res = asyncio.run(ensure_dhan_token_healthy(b))

    assert res["action"] == "refreshed_via_RenewToken"
    assert saved == ["ROTATED_ACCESS_TOKEN_XYZ"]


def test_dhan_profile_200_unparseable_ignores_jwt_for_renew(monkeypatch):
    import base64
    import json

    from analyst.dhan_token_manager_8510 import ensure_dhan_token_healthy

    renew_called = {"n": 0}
    exp_past = int(time.time()) + 3600  # JWT ~1h — would renew if misused on HTTP 200
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp_past}).encode()).decode().rstrip("=")
    tok = f"hdr.{payload}.sig"

    class _Broker:
        access_token = tok

        def is_configured(self):
            return True

        def _headers(self):
            return {"access-token": tok, "client-id": "111"}

    async def _profile(*_a, **_k):
        return ({"tokenValidity": "not-a-date", "dataPlan": "Active"}, 200, "")

    async def _renew(*_a, **_k):
        renew_called["n"] += 1
        return "SHOULD_NOT_USE"

    monkeypatch.setattr("analyst.dhan_token_manager_8510._get_profile", _profile)
    monkeypatch.setattr("analyst.dhan_token_manager_8510._renew_token", _renew)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", tok)

    res = asyncio.run(ensure_dhan_token_healthy(types.SimpleNamespace(broker=_Broker())))

    assert res["action"] == "profile_ok"
    assert renew_called["n"] == 0


def test_merge_structural_overlay_defaults():
    sc = {"ema8_prototype": {"enabled": True}}
    merge_ema8_prototype_desk_defaults(sc)
    assert sc["ema8_prototype"]["htf_1h_trend_gate_enabled"] is True
    assert sc["ema8_prototype"]["min_ribbon_sep_pts"] == 4.0


def test_live_structural_blocks_ribbon_and_audits(tmp_path, monkeypatch):
    from analyst.ema8_prototype_live_structural_8510 import check_live_structural_entry
    from analyst.test_live_exit_orders_8510 import FakeBroker, make_test_backend
    from analyst.trade_decision_audit_8510 import read_trade_decisions, record_trade_decision

    b = make_test_backend(tmp_path, FakeBroker(configured=False))
    b.scanner_cfg = {
        "ema8_prototype": {
            "htf_1h_trend_gate_enabled": False,
            "min_ribbon_sep_pts": 4.0,
        }
    }

    class _Ctx:
        bars = [{"ts": 100, "e4": 25000.0, "e8": 24998.0, "close": 25001.0}]
        df_15m = None

        def last_closed_1h_before(self, _ts):
            return None

    monkeypatch.setattr(
        "analyst.ema8_prototype_live_structural_8510.get_session_structural_ctx",
        lambda _backend, session_day=None: _Ctx(),
    )
    monkeypatch.setattr(
        "analyst.ema8_prototype_8510.current_nse_15m_open_ts",
        lambda now=None: 100,
    )

    sig = {"strategy_id": "EMA8_PROTOTYPE_LONG", "direction": "LONG", "entry_bar_open_ts": 100}
    ok, code, det = check_live_structural_entry(b, sig)
    assert ok is False
    assert code == "SKIPPED:RIBBON_SEP"

    record_trade_decision(
        b,
        event_type="ENTRY_BLOCKED",
        reason_code=code,
        detail=det,
        lane="prototype",
    )
    rows = read_trade_decisions(b.ledger_db, limit=5)
    assert rows[-1]["reason_code"] == "SKIPPED:RIBBON_SEP"
    assert rows[-1]["event_type"] == "ENTRY_BLOCKED"


def test_live_structural_blocks_htf_1h_gate(tmp_path, monkeypatch):
    from analyst.ema8_prototype_live_structural_8510 import check_live_structural_entry
    from analyst.test_live_exit_orders_8510 import FakeBroker, make_test_backend

    b = make_test_backend(tmp_path, FakeBroker(configured=False))
    b.scanner_cfg = {
        "ema8_prototype": {
            "htf_1h_trend_gate_enabled": True,
            "min_ribbon_sep_pts": 0.0,
        }
    }

    class _Ctx:
        bars = [{"ts": 100, "e4": 25010.0, "e8": 25000.0, "close": 25005.0}]
        df_15m = None

        def last_closed_1h_before(self, _ts):
            return {"close": 24900.0, "e4": 24950.0, "e8": 24980.0}

    monkeypatch.setattr(
        "analyst.ema8_prototype_live_structural_8510.get_session_structural_ctx",
        lambda _backend, session_day=None: _Ctx(),
    )
    monkeypatch.setattr(
        "analyst.ema8_prototype_8510.current_nse_15m_open_ts",
        lambda now=None: 100,
    )

    sig = {"strategy_id": "EMA8_PROTOTYPE_LONG", "direction": "LONG", "entry_bar_open_ts": 100}
    ok, code, _det = check_live_structural_entry(b, sig)
    assert ok is False
    assert code == "SKIPPED:HTF_1H_GATE"


def test_live_structural_allows_config4_aligned_entry(tmp_path, monkeypatch):
    from analyst.ema8_prototype_live_structural_8510 import check_live_structural_entry
    from analyst.test_live_exit_orders_8510 import FakeBroker, make_test_backend

    b = make_test_backend(tmp_path, FakeBroker(configured=False))
    b.scanner_cfg = {
        "ema8_prototype": {
            "htf_1h_trend_gate_enabled": True,
            "min_ribbon_sep_pts": 4.0,
        }
    }

    class _Ctx:
        bars = [{"ts": 100, "e4": 25010.0, "e8": 25000.0, "close": 25005.0}]
        df_15m = None

        def last_closed_1h_before(self, _ts):
            return {"close": 25100.0, "e4": 25090.0, "e8": 25080.0}

    monkeypatch.setattr(
        "analyst.ema8_prototype_live_structural_8510.get_session_structural_ctx",
        lambda _backend, session_day=None: _Ctx(),
    )
    monkeypatch.setattr(
        "analyst.ema8_prototype_8510.current_nse_15m_open_ts",
        lambda now=None: 100,
    )

    sig = {"strategy_id": "EMA8_PROTOTYPE_LONG", "direction": "LONG", "entry_bar_open_ts": 100}
    ok, code, det = check_live_structural_entry(b, sig)
    assert ok is True
    assert code == ""
    assert det == ""


def test_recover_spot_uses_trusted_cache_when_rest_fails(monkeypatch):
    import asyncio
    import time
    import types

    from analyst.dhan_spot_rest_fallback_8510 import recover_nifty_spot_for_entry

    async def _fail_rest(*_a, **_k):
        return {}, "HTTP 401"

    monkeypatch.setattr(
        "analyst.dhan_spot_rest_fallback_8510.entry_rest_ltp_lookup",
        _fail_rest,
    )

    b = types.SimpleNamespace()
    b.broker = types.SimpleNamespace(is_configured=lambda: True)
    b.cached_telemetry = {
        "spot": {
            "price": 25123.5,
            "is_stale": True,
            "updated_epoch": time.time() - 8.0,
            "status": "STALE",
        }
    }

    ok, _msg = asyncio.run(recover_nifty_spot_for_entry(b, market_open=True))
    assert ok is True
    assert b.cached_telemetry["spot"]["is_stale"] is False
    assert float(b.cached_telemetry["spot"]["price"]) > 10000


def test_dhan_token_expired_401_logged_once():
    from analyst.terminal8510_backend import DhanBroker

    b = DhanBroker("https://api.dhan.co/v2", {})
    b.note_dhan_token_expired_401("/marketfeed/ltp")
    assert b.last_connected_status.get("status") == "DHAN_TOKEN_EXPIRED_401"
    b.note_dhan_token_expired_401("/optionchain")
    assert b.last_connected_status.get("status") == "DHAN_TOKEN_EXPIRED_401"


def test_trade_decision_audit_throttles_repeat_intrabar(tmp_path):
    from analyst.trade_decision_audit_8510 import read_trade_decisions, record_trade_decision
    from analyst.test_live_exit_orders_8510 import FakeBroker, make_test_backend

    b = make_test_backend(tmp_path, FakeBroker(configured=False))
    ok1 = record_trade_decision(
        b,
        event_type="INTRABAR_EVAL",
        reason_code="ARMED_WAIT",
        detail="armed LONG blocked HTF",
        context={"armed": True, "direction": "LONG"},
    )
    ok2 = record_trade_decision(
        b,
        event_type="INTRABAR_EVAL",
        reason_code="ARMED_WAIT",
        detail="armed LONG blocked HTF",
        context={"armed": True, "direction": "LONG"},
    )
    assert ok1 is True
    assert ok2 is False
    assert len(read_trade_decisions(b.ledger_db, limit=5)) == 1


def test_update_credentials_writes_client_id_with_token(tmp_path, monkeypatch):
    from analyst.terminal8510_backend import DhanBroker

    env_path = tmp_path / ".env"
    env_path.write_text("DHAN_CLIENT_ID=111222333\nDHAN_ACCESS_TOKEN=oldtok\n", encoding="utf-8")
    monkeypatch.setattr(
        "analyst.terminal8510_backend.ROOT",
        tmp_path,
    )
    cfg_path = tmp_path / "analyst" / "terminal8510_config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text('{"dhan": {"client_id": "111222333"}}', encoding="utf-8")

    broker = DhanBroker("https://api.dhan.co/v2", {"dhan": {"client_id": "111222333"}})
    broker.update_credentials(access_token="new_access_token_value_xyz")

    text = env_path.read_text(encoding="utf-8")
    assert "DHAN_CLIENT_ID=111222333" in text
    assert "DHAN_ACCESS_TOKEN=new_access_token_value_xyz" in text