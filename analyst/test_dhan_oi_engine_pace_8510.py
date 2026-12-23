"""DhanOIEngine resets cross-process optionchain pace streak on HTTP 200."""
from __future__ import annotations

import json

from analyst.dhan_cross_process_pace_8510 import (
    _state_path,
    note_dhan_rate_limited,
    reset_pace_state_for_tests,
)


class _Resp:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload or {"status": "success", "data": []}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_oi_post_calls_success_reset_on_200(tmp_path, monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    reset_pace_state_for_tests()
    note_dhan_rate_limited("optionchain")
    note_dhan_rate_limited("optionchain")
    note_dhan_rate_limited("optionchain")
    path = _state_path("optionchain")
    assert int(json.loads(path.read_text()).get("consecutive_429") or 0) == 3

    from analyst.dhan_oi_engine import DhanOIEngine

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, headers=None, **kwargs):
            return _Resp(200, {"status": "success", "data": ["2026-12-30"]})

    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "tok" * 8)
    monkeypatch.setenv("DHAN_CLIENT_ID", "cid")
    monkeypatch.setattr("analyst.dhan_oi_engine.httpx.Client", _Client)
    eng = DhanOIEngine(
        cfg={"request_timeout_seconds": 1, "poll_seconds": 0},
        db_path=tmp_path / "oi.sqlite3",
        headers_provider=lambda: {"access-token": "tok" * 8, "client-id": "cid"},
    )
    eng._post("/optionchain/expirylist", {"UnderlyingScrip": 13, "UnderlyingSeg": "IDX_I"})
    st = json.loads(path.read_text())
    assert int(st.get("consecutive_429") or 0) == 0