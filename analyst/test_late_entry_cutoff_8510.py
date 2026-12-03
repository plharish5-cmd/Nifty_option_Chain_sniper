"""Late-session prototype entry cutoffs (exits unaffected)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from analyst.ema_lane_entry_gate_8510 import prototype_late_entry_blocked

IST = ZoneInfo("Asia/Kolkata")


def _at(hhmm: str) -> datetime:
    h, m = [int(x) for x in hhmm.split(":")]
    return datetime(2026, 12, 3, h, m, tzinfo=IST)


@pytest.mark.parametrize(
    "hhmm,expect_block",
    [
        ("14:29", False),
        ("14:30", True),
        ("15:14", True),
    ],
)
def test_1hr_prototype_late_cutoff(hhmm, expect_block):
    cfg = {"ema8_prototype_1hr": {"last_entry_hhmm": "14:30"}}
    blocked, msg = prototype_late_entry_blocked(cfg, "EMA8_PROTOTYPE_1HR_LONG", _at(hhmm))
    assert blocked is expect_block
    if expect_block:
        assert "14:30" in msg and "1HR" in msg


@pytest.mark.parametrize(
    "hhmm,expect_block",
    [
        ("14:59", False),
        ("15:00", True),
        ("15:05", True),
    ],
)
def test_15m_prototype_late_cutoff(hhmm, expect_block):
    cfg = {"ema8_prototype": {"last_entry_hhmm": "15:00"}}
    blocked, msg = prototype_late_entry_blocked(cfg, "EMA8_PROTOTYPE_LONG", _at(hhmm))
    assert blocked is expect_block
    if expect_block:
        assert "15:00" in msg and "15m" in msg


def test_late_cutoff_does_not_apply_to_exits_or_other_strategies():
    cfg = {"ema8_prototype": {"last_entry_hhmm": "15:00"}}
    assert prototype_late_entry_blocked(cfg, "CROSSOVER_LONG", _at("15:30")) == (False, "")
    assert prototype_late_entry_blocked(cfg, "H1_FLAGSHIP_LONG", _at("15:30")) == (False, "")