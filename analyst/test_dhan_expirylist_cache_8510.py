"""Daily expirylist cache + REST expiry_list single-HTTP guarantee."""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from analyst.dhan_expirylist_cache_8510 import (
    clear_expirylist_cache_for_tests,
    fetch_expirylist_sync,
    get_cached_expirylist,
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

