"""8600 DhanREST expiry_list: one HTTP POST per (IST day, scrip, seg)."""
from __future__ import annotations

from typing import Any, Dict, List

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ICT_DATA_DIR", str(Path(__file__).resolve().parent / ".data"))
os.environ.setdefault("DHAN_ACCESS_TOKEN", "test-token-not-a-secret")
os.environ.setdefault("DHAN_CLIENT_ID", "test-client")

from analyst.dhan_expirylist_cache_8510 import clear_expirylist_cache_for_tests
from analyst.dhan_cross_process_pace_8510 import reset_pace_state_for_tests
from app.dhan.rest import DhanREST


def test_expiry_list_single_http_per_session_day(monkeypatch, tmp_path):
    monkeypatch.setenv("DHAN_PACE_DIR", str(tmp_path))
    clear_expirylist_cache_for_tests()
    reset_pace_state_for_tests()
    rest = DhanREST()
    payloads: List[Dict[str, Any]] = []

    async def fake_call(self, method, path, bucket, body=None, retries=3, extra_headers=None):
        if "expirylist" in path:
            payloads.append(body)
            return {"data": ["2026-12-23"]}
        raise AssertionError(path)

    monkeypatch.setattr(DhanREST, "_call", fake_call)
    monkeypatch.setattr(DhanREST, "headers", lambda self: {"access-token": "x", "client-id": "y"})

    async def _run():
        ex1 = await rest.expiry_list()
        ex2 = await rest.expiry_list()
        assert ex1 == ex2 == ["2026-12-23"]
        assert len(payloads) == 1

    asyncio.run(_run())