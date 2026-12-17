"""Cross-process Dhan pacing helpers."""
from __future__ import annotations

import time

from analyst.dhan_cross_process_pace_8510 import (
    cache_expirylist,
    load_cached_expirylist,
    reset_pace_state_for_tests,
    wait_marketfeed_slot,
)


def test_marketfeed_pace_enforces_gap(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    wait_marketfeed_slot(0.15)
    t0 = time.monotonic()
    wait_marketfeed_slot(0.15)
    assert time.monotonic() - t0 >= 0.12


def test_expirylist_cached_per_session_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    cache_expirylist("2026-12-17", ["2026-12-18", "2026-12-23"])
    got = load_cached_expirylist("2026-12-17")
    assert got == ["2026-12-18", "2026-12-23"]
    assert load_cached_expirylist("2026-12-16") is None