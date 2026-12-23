"""Daily expirylist cache + REST expiry_list single-HTTP guarantee."""
from __future__ import annotations

import json
import time
from typing import List

import pytest

from analyst.dhan_expirylist_cache_8510 import (
    clear_expirylist_cache_for_tests,
    fetch_expirylist_sync,
    get_cached_expirylist,
    store_expirylist,
)


def test_fetch_expirylist_sync_one_http_per_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    clear_expirylist_cache_for_tests()
    from analyst.dhan_cross_process_pace_8510 import reset_pace_state_for_tests

    reset_pace_state_for_tests()
    calls: List[int] = []

    def post_fn():
        calls.append(1)
        return 200, {"data": ["2026-12-23", "2026-12-30"]}

    a = fetch_expirylist_sync(post_fn, session_day="2026-12-22")
    b = fetch_expirylist_sync(post_fn, session_day="2026-12-22")
    assert a == b == ["2026-12-23", "2026-12-30"]
    assert len(calls) == 1
    assert get_cached_expirylist(session_day="2026-12-22") == a


def test_cached_file_drops_expiries_before_session_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    clear_expirylist_cache_for_tests()
    path = tmp_path / "expirylist_2026-12-23_13_IDX_I.json"
    path.write_text(
        json.dumps(
            {
                "day": "2026-12-23",
                "scrip": 13,
                "seg": "IDX_I",
                "expiries": ["2026-12-22", "2026-12-29"],
                "saved_wall": time.time(),
            }
        ),
        encoding="utf-8",
    )
    got = get_cached_expirylist(session_day="2026-12-23")
    assert got == ["2026-12-29"]


def test_store_skips_cache_when_only_expired_dates(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    clear_expirylist_cache_for_tests()
    store_expirylist(["2026-12-22"], session_day="2026-12-23")
    assert get_cached_expirylist(session_day="2026-12-23") is None
    assert not (tmp_path / "expirylist_2026-12-23_13_IDX_I.json").exists()


def test_optionchain_400_puts_expiry_in_cooldown(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    clear_expirylist_cache_for_tests()
    from analyst.dhan_cross_process_pace_8510 import reset_pace_state_for_tests

    reset_pace_state_for_tests()
    from analyst.dhan_expirylist_cache_8510 import (
        fetch_optionchain_sync,
        mark_optionchain_expiry_bad,
        optionchain_expiry_in_cooldown,
    )

    mark_optionchain_expiry_bad("2026-12-22", cooldown_sec=30.0)
    assert optionchain_expiry_in_cooldown("2026-12-22")

    def _post_bad():
        return 400, {}

    with pytest.raises(RuntimeError, match="cooldown"):
        fetch_optionchain_sync(_post_bad, expiry="2026-12-22")

