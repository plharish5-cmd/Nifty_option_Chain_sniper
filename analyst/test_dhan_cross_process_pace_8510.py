"""Cross-process Dhan pacing helpers."""
from __future__ import annotations

import threading
import time

from analyst.dhan_cross_process_pace_8510 import (
    cache_expirylist,
    load_cached_expirylist,
    reset_pace_state_for_tests,
    wait_charts_intraday_slot,
    wait_marketfeed_slot,
)


def test_marketfeed_pace_enforces_gap(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    wait_marketfeed_slot(0.15)
    t0 = time.monotonic()
    wait_marketfeed_slot(0.15)
    assert time.monotonic() - t0 >= 0.12


def test_marketfeed_pace_concurrent_threads_min_gap(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    gap = 1.15
    stamps: list = []
    lock = threading.Lock()

    def worker():
        wait_marketfeed_slot(gap)
        with lock:
            stamps.append(time.monotonic())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    stamps.sort()
    for i in range(1, len(stamps)):
        assert stamps[i] - stamps[i - 1] >= gap - 0.05, stamps


def test_charts_intraday_pace_separate_bucket(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    wait_marketfeed_slot(0.2)
    t0 = time.monotonic()
    wait_charts_intraday_slot(0.2)
    assert time.monotonic() - t0 < 0.15


def test_expirylist_cached_per_session_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    cache_expirylist("2026-12-17", ["2026-12-18", "2026-12-23"])
    got = load_cached_expirylist("2026-12-17")
    assert got == ["2026-12-18", "2026-12-23"]
    assert load_cached_expirylist("2026-12-16") is None