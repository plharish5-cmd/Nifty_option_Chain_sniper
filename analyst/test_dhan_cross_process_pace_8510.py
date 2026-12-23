"""Cross-process Dhan pacing helpers."""
from __future__ import annotations

import json
import threading
import time

from analyst.dhan_cross_process_pace_8510 import (
    MIN_MARKETFEED_GAP_SEC,
    MARKETFEED_429_BACKOFF_SEC,
    OPTIONCHAIN_429_BACKOFF_SEC,
    backoff_seconds_for_consecutive_429,
    cache_expirylist,
    load_cached_expirylist,
    note_dhan_rate_limited,
    note_dhan_request_success,
    paced_dhan_request,
    normalize_pace_state,
    reset_pace_state_for_tests,
    _state_path,
)


def test_paced_request_post_response_spacing_with_slow_http(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    gap = 1.25
    stamps: list = []
    lock = threading.Lock()

    def slow_call():
        with paced_dhan_request("marketfeed", gap):
            time.sleep(0.35)
        with lock:
            stamps.append(time.monotonic())

    t1 = threading.Thread(target=slow_call)
    t2 = threading.Thread(target=slow_call)
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)
    stamps.sort()
    assert len(stamps) == 2
    assert stamps[1] - stamps[0] >= gap - 0.08


def test_marketfeed_429_backoff_blocks_next_acquire(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    note_dhan_rate_limited("marketfeed")
    t0 = time.monotonic()
    with paced_dhan_request("marketfeed", 0.05):
        pass
    assert time.monotonic() - t0 >= MARKETFEED_429_BACKOFF_SEC - 0.15


def test_charts_intraday_pace_separate_bucket(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    with paced_dhan_request("marketfeed", 0.2):
        time.sleep(0.02)
    t0 = time.monotonic()
    with paced_dhan_request("charts_intraday", 0.2):
        pass
    assert time.monotonic() - t0 < 0.15


def test_concurrent_threads_respect_in_flight(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    gap = 0.4
    def worker():
        with paced_dhan_request("marketfeed", gap):
            time.sleep(0.15)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    elapsed = time.monotonic() - t0
    assert elapsed >= gap * 3 - 0.2


def test_expirylist_cached_per_session_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    cache_expirylist("2026-12-17", ["2026-12-18", "2026-12-23"])
    got = load_cached_expirylist("2026-12-17")
    assert got == ["2026-12-18", "2026-12-23"]
    assert load_cached_expirylist("2026-12-16") is None


def test_default_marketfeed_gap_constant():
    assert MIN_MARKETFEED_GAP_SEC >= 1.25


def test_stale_in_flight_expires_after_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    path = _state_path("marketfeed")
    path.write_text(
        json.dumps(
            {
                "in_flight": 1,
                "in_flight_since_wall": time.time() - 25.0,
            }
        )
    )
    t0 = time.monotonic()
    with paced_dhan_request("marketfeed", 0.05):
        pass
    assert time.monotonic() - t0 < 1.5


def test_consecutive_429_escalates_marketfeed_backoff(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    note_dhan_rate_limited("marketfeed")
    note_dhan_rate_limited("marketfeed")
    note_dhan_rate_limited("marketfeed")
    t0 = time.monotonic()
    with paced_dhan_request("marketfeed", 0.05):
        pass
    assert time.monotonic() - t0 >= 10.0 - 0.25


def test_429_then_200_then_429_restarts_ladder_at_step_one(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    note_dhan_rate_limited("optionchain")
    note_dhan_rate_limited("optionchain")
    path = _state_path("optionchain")
    st = json.loads(path.read_text())
    assert int(st.get("consecutive_429") or 0) == 2
    note_dhan_request_success("optionchain")
    note_dhan_rate_limited("optionchain")
    st2 = json.loads(path.read_text())
    assert int(st2.get("consecutive_429") or 0) == 1
    assert backoff_seconds_for_consecutive_429("optionchain", 1) == OPTIONCHAIN_429_BACKOFF_SEC
    t0 = time.monotonic()
    with paced_dhan_request("optionchain", 0.05):
        pass
    elapsed = time.monotonic() - t0
    assert elapsed < OPTIONCHAIN_429_BACKOFF_SEC * 1.75, "second 429 should use ~6s backoff, not 12s step-2"
    assert elapsed >= OPTIONCHAIN_429_BACKOFF_SEC - 0.35


def test_consecutive_429_resets_on_success(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    note_dhan_rate_limited("optionchain")
    note_dhan_rate_limited("optionchain")
    path = _state_path("optionchain")
    st = json.loads(path.read_text())
    assert int(st.get("consecutive_429") or 0) == 2
    note_dhan_request_success("optionchain")
    st2 = json.loads(path.read_text())
    assert int(st2.get("consecutive_429") or 0) == 0
    assert backoff_seconds_for_consecutive_429("marketfeed", 1) == MARKETFEED_429_BACKOFF_SEC
    assert backoff_seconds_for_consecutive_429("optionchain", 3) == 24.0
    assert backoff_seconds_for_consecutive_429("optionchain", 9) == 30.0


def test_reboot_resets_future_monotonic_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    future_mono = time.monotonic() + 500.0
    st = normalize_pace_state({"last_complete_mono": future_mono, "in_flight": 0})
    assert st["last_complete_wall"] == 0.0
    path = _state_path("marketfeed")
    path.write_text(json.dumps({"last_complete_mono": future_mono, "in_flight": 0}))
    t0 = time.monotonic()
    with paced_dhan_request("marketfeed", 0.05):
        pass
    assert time.monotonic() - t0 < 0.5