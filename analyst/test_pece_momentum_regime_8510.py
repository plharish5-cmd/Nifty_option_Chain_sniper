"""Enhanced PE-CE momentum regimes, gates, CSV replay (Dec 30 fixture)."""
from __future__ import annotations

from pathlib import Path

import analyst.pece_momentum_8510 as pece_mod
from analyst.pece_momentum_8510 import PeCeMomentumTracker, replay_csv_fixture, snapshot_from_day_cumulative
from analyst.pece_momentum_gate_8510 import evaluate_pece_entry_gate

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "PE_CE_NIFTY_2026-12-30.csv"
DAY = "2026-12-30"


class _BackendStub:
    def __init__(self, tracker: PeCeMomentumTracker, cfg=None):
        self.local_pece_momentum = tracker
        self.cfg = {"scanner": {"local_pece_momentum": cfg or {}}}


def _tracker(**cfg) -> PeCeMomentumTracker:
    pece_mod._GLOBAL_TRACKER = None
    return PeCeMomentumTracker({"persist": False, "csv_export": False, **cfg})


def _ts(hm: str) -> float:
    return snapshot_from_day_cumulative(DAY, hm, 0, 0)["timestamp_epoch"]


def test_fixture_regime_flags():
    tr = _tracker()
    replay_csv_fixture(tr, FIXTURE)
    for hm in ("09:43", "09:44", "09:45", "09:46"):
        st = tr.public_dict(_ts(hm))["opt_state"]
        assert st == "PUT_EXHAUSTION_TOP_WARN", f"{hm} expected exhaustion, got {st}"
    for hm in ("09:47", "09:48", "09:49", "09:50"):
        st = tr.public_dict(_ts(hm))["opt_state"]
        assert st == "CALL_COVER_MASK_FAKE_BULL", f"{hm} expected fake bull, got {st}"
    s07 = tr.public_dict(_ts("10:07"))
    assert s07["opt_state"] == "BEARISH_ROLLOVER"
    assert float(s07["net_5m"] or 0) < -10.0
    s_mid = tr.public_dict(_ts("14:30"))
    assert float(s_mid["cusum_dn"] or 0) > float(s07["cusum_dn"] or 0) + 1.0
    s15 = tr.public_dict(_ts("15:20"))
    assert s15["cusum_dn"] >= -12.0


def test_log_only_never_blocks():
    tr = _tracker(mode="log_only")
    replay_csv_fixture(tr, FIXTURE)
    gate = evaluate_pece_entry_gate(_BackendStub(tr), strategy_id="STAGE_2_LONG", side="BUY")
    assert gate["blocks_trade"] is False


def test_block_opposite_bear_blocks_buy_not_sell():
    tr = _tracker(mode="block_opposite")
    replay_csv_fixture(tr, FIXTURE)
    ts = _ts("10:08")
    at = tr.public_dict(ts)
    assert at["opt_state"] == "BEARISH_ROLLOVER"
    buy = evaluate_pece_entry_gate(
        _BackendStub(tr, {"mode": "block_opposite"}),
        strategy_id="EMA8_PROTOTYPE_LONG",
        side="BUY",
        now_ts=ts,
    )
    sell = evaluate_pece_entry_gate(
        _BackendStub(tr, {"mode": "block_opposite"}),
        strategy_id="EMA8_PROTOTYPE_SHORT",
        side="SELL",
        now_ts=ts,
    )
    assert buy["blocks_trade"] is True
    assert sell["blocks_trade"] is False


def test_stale_fail_open():
    tr = _tracker(max_age_sec=180)
    gate = evaluate_pece_entry_gate(_BackendStub(tr, {"max_age_sec": 180, "mode": "block_opposite"}), strategy_id="STAGE_2_LONG", side="BUY")
    assert gate["blocks_trade"] is False
    assert "stale" in gate["reason"].lower()