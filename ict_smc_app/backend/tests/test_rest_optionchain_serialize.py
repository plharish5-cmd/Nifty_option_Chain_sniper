"""8600 DhanREST: one in-process optionchain caller at a time (retries included)."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("ICT_DATA_DIR", str(BACKEND_DIR / "tests" / ".data"))
os.environ.setdefault("DHAN_ACCESS_TOKEN", "test-token-not-a-secret")
os.environ.setdefault("DHAN_CLIENT_ID", "test-client")

from app.dhan.rest import DhanREST


class _SeqResp:
    def __init__(self, status_code: int = 200):
        self.status_code = status_code
        self.text = "{}"

    def json(self):
        return {"data": {}}


def test_concurrent_optionchain_calls_do_not_overlap(monkeypatch):
    monkeypatch.setenv("DHAN_PACE_DIR", str(Path(__file__).resolve().parent / ".pace_opt"))
    from analyst.dhan_cross_process_pace_8510 import reset_pace_state_for_tests

    reset_pace_state_for_tests()
    rest = DhanREST()
    stamps: list = []

    async def slow_request(*_a, **_k):
        stamps.append(("start", time.monotonic()))
        await asyncio.sleep(0.08)
        stamps.append(("end", time.monotonic()))
        return _SeqResp(200)

    rest.client.request = slow_request  # type: ignore[method-assign]

    async def _run():
        await asyncio.gather(
            rest._call("POST", "/optionchain", "chain", {"Expiry": "2026-12-30"}),
            rest._call("POST", "/optionchain", "chain", {"Expiry": "2026-12-30"}),
        )

    asyncio.run(_run())
    starts = [t for k, t in stamps if k == "start"]
    ends = [t for k, t in stamps if k == "end"]
    assert len(starts) == 2 and len(ends) == 2
    assert ends[0] <= starts[1] + 1e-4, "second optionchain call must wait for first to finish"