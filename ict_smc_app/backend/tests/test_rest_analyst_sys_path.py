"""8600 DhanREST must resolve analyst/* when only backend/ is on sys.path (no live_sheet shim)."""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
OC_ROOT = BACKEND_DIR.parent.parent


def _fresh_sys_path_backend_only() -> list:
    kept = [p for p in sys.path if Path(p).resolve() != OC_ROOT.resolve()]
    return [str(BACKEND_DIR)] + kept


def test_dhan_rest_adds_oc_root_without_live_sheet_import(monkeypatch):
    monkeypatch.chdir(BACKEND_DIR)
    monkeypatch.setenv("ICT_DATA_DIR", str(BACKEND_DIR / "tests" / ".data"))
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "test-token-not-a-secret")
    monkeypatch.setenv("DHAN_CLIENT_ID", "test-client")
    sys.path[:] = _fresh_sys_path_backend_only()
    assert str(OC_ROOT) not in sys.path
    if "app.dhan.rest" in sys.modules:
        del sys.modules["app.dhan.rest"]
    rest_mod = importlib.import_module("app.dhan.rest")
    assert str(OC_ROOT) in sys.path
    rest_mod._ensure_oc_root_on_sys_path()
    bucket, gap = rest_mod._pace_bucket_for_path("/optionchain/expirylist")
    assert bucket == "optionchain"
    assert gap and gap >= 3.0