"""Scoped duplicate contract + prototype cooldown (trade_decision_audit fixes)."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from analyst.ema_lane_entry_gate_8510 import (
    identical_contract_open_blocks,
    signal_cooldown_seconds,
    stamp_signal_cooldown_on_exit,
)


def _backend(*, proto_paper: bool = False, rev_paper: bool = True):
    b = SimpleNamespace(
        scanner_cfg={"signal_cooldown_5m_min": 5.0},
        strategy_cooldowns={},
    )

    def will_paper(_b, sid: str) -> bool:
        if sid.startswith("EMA8_PROTOTYPE") and not sid.startswith("EMA8_PROTOTYPE_1HR"):
            return proto_paper
        if sid.startswith("EMA8_PROTOTYPE_1HR"):
            return proto_paper
        return rev_paper

    b._will_paper = will_paper
    return b


def test_paper_position_does_not_block_live_prototype_same_symbol(monkeypatch):
    import analyst.lane_live_routing_8510 as routing

    monkeypatch.setattr(routing, "order_will_be_paper", lambda b, sid: b._will_paper(b, sid))
    b = _backend(proto_paper=False, rev_paper=True)
    open_pos = [
        {
            "symbol": "NIFTY 02 DEC 26000 CE",
            "status": "OPEN",
            "strategy_id": "CROSSOVER_BULLISH",
            "live_filled": 0,
            "mode": "PAPER",
        }
    ]
    blocked, _ = identical_contract_open_blocks(
        b, "NIFTY 02 DEC 26000 CE", "EMA8_PROTOTYPE_LONG", open_pos
    )
    assert blocked is False


def test_proto_1hr_does_not_block_proto_15m_same_symbol(monkeypatch):
    import analyst.lane_live_routing_8510 as routing

    monkeypatch.setattr(routing, "order_will_be_paper", lambda b, sid: b._will_paper(b, sid))
    b = _backend(proto_paper=True)
    open_pos = [
        {
            "symbol": "NIFTY 02 DEC 26000 CE",
            "status": "OPEN",
            "strategy_id": "EMA8_PROTOTYPE_LONG",
            "live_filled": 0,
        }
    ]
    blocked, _ = identical_contract_open_blocks(
        b, "NIFTY 02 DEC 26000 CE", "EMA8_PROTOTYPE_1HR_LONG", open_pos
    )
    assert blocked is False


def test_same_lane_same_book_blocks(monkeypatch):
    import analyst.lane_live_routing_8510 as routing

    monkeypatch.setattr(routing, "order_will_be_paper", lambda b, sid: b._will_paper(b, sid))
    b = _backend(proto_paper=True)
    open_pos = [
        {
            "symbol": "NIFTY 02 DEC 26000 CE",
            "status": "OPEN",
            "strategy_id": "EMA8_PROTOTYPE_LONG",
            "live_filled": 0,
        }
    ]
    blocked, why = identical_contract_open_blocks(
        b, "NIFTY 02 DEC 26000 CE", "EMA8_PROTOTYPE_LONG", open_pos
    )
    assert blocked is True
    assert "Identical contract" in why


def test_prototype_cooldown_is_30_seconds():
    assert signal_cooldown_seconds({"signal_cooldown_5m_min": 5.0}, "EMA8_PROTOTYPE_LONG") == 30.0
    assert signal_cooldown_seconds({"signal_cooldown_5m_min": 5.0}, "CROSSOVER_BULLISH") == 300.0


def test_exit_restamps_prototype_cooldown():
    b = MagicMock()
    b.strategy_cooldowns = {"EMA8_PROTOTYPE_LONG": time.time() - 400}
    stamp_signal_cooldown_on_exit(b, "EMA8_PROTOTYPE_LONG")
    assert time.time() - b.strategy_cooldowns["EMA8_PROTOTYPE_LONG"] < 2.0