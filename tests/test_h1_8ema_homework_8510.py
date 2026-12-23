"""H1 8-EMA homework trigger keys, consumed bars, live entry spot."""
from __future__ import annotations

import time

import pytest

from analyst.h1_8ema_homework_8510 import (
    homework_entry_spot,
    homework_trigger_key,
    is_homework_trigger_consumed,
    mark_homework_trigger_consumed,
    retry_queue_key,
)


class _FakeBackend:
    scanner_cfg = {}
    cached_telemetry = {
        "spot": {"price": 25750.0, "updated_epoch": time.time()},
    }


def test_homework_trigger_key_stable():
    sig = {
        "strategy_id": "H1_8EMA_SUPPORT_LONG",
        "asof_15m_open_ts": 1734500100,
        "h1_bar_open_ts": 1734499200,
    }
    assert homework_trigger_key(sig) == "H1_8EMA_SUPPORT_LONG|15:1734500100|1h:1734499200"
    assert retry_queue_key(sig) == homework_trigger_key(sig)


def test_consumed_prevents_retrigger(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    key = "H1_8EMA_SUPPORT_LONG|15:1|1h:2"
    assert not is_homework_trigger_consumed(db, key)
    mark_homework_trigger_consumed(db, key, strategy_id="H1_8EMA_SUPPORT_LONG")
    assert is_homework_trigger_consumed(db, key)


def test_homework_entry_spot_prefers_fresh_telemetry():
    backend = _FakeBackend()
    backend.cached_telemetry = {
        "spot": {"price": 25635.0, "updated_epoch": time.time()},
    }
    sig = {"index_price": 25600.0}
    spot = homework_entry_spot(backend, sig)
    assert spot == 25635.0


def test_homework_entry_spot_falls_back_to_signal_bar():
    backend = _FakeBackend()
    backend.cached_telemetry = {"spot": {"price": 25750.0, "updated_epoch": time.time() - 9999}}
    sig = {"index_price": 25600.0}
    assert homework_entry_spot(backend, sig) == 25600.0


def test_homework_entry_spot_rejects_telemetry_outlier_vs_signal_bar():
    backend = _FakeBackend()
    backend.cached_telemetry = {
        "spot": {"price": 25360.80, "updated_epoch": time.time(), "is_stale": False},
    }
    sig = {"index_price": 25446.30}
    assert homework_entry_spot(backend, sig) == pytest.approx(25446.30)


def test_homework_entry_spot_ignores_stale_flagged_telemetry():
    backend = _FakeBackend()
    backend.cached_telemetry = {
        "spot": {"price": 25360.80, "updated_epoch": time.time(), "is_stale": True},
    }
    sig = {"index_price": 25446.30}
    assert homework_entry_spot(backend, sig) == pytest.approx(25446.30)