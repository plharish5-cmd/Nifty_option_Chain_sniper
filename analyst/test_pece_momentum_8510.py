"""PE-CE momentum tracker — Dec 30-style replay (09:40–10:15, 15:00–15:29)."""
from __future__ import annotations

import analyst.pece_momentum_8510 as pece_mod
from analyst.pece_momentum_8510 import PeCeMomentumTracker, snapshot_from_day_cumulative

DAY = "2026-12-30"


def _tracker() -> PeCeMomentumTracker:
    pece_mod._GLOBAL_TRACKER = None
    return PeCeMomentumTracker({"persist": False, "mode": "log_only"})


def _ingest_series(tracker: PeCeMomentumTracker, rows):
    for row in rows:
        if len(row) == 3:
            hm, put_l, call_l = row
            fut = None
        else:
            hm, put_l, call_l, fut = row
        snap = snapshot_from_day_cumulative(DAY, hm, put_l, call_l, fut_lakh=fut)
        fut_ctx = {"fut_oi_chg_day": fut, "fut_ltp": 26000.0} if fut is not None else None
        tracker.ingest_snapshot(snap, fut_ctx=fut_ctx)


def test_dec30_morning_flow_slope_streak():
    tracker = _tracker()
    morning = []
    put_l, call_l = 100.0, 98.0
    for m in range(40, 47):
        if m > 40:
            put_l += 1.0
        morning.append((f"09:{m:02d}", put_l, call_l))
    for m in range(47, 55):
        put_l -= 0.6
        call_l += 0.4
        morning.append((f"09:{m:02d}", round(put_l, 2), round(call_l, 2)))
    for m in range(55, 60):
        put_l -= 1.0
        call_l += 0.5
        morning.append((f"09:{m:02d}", round(put_l, 2), round(call_l, 2)))
    for m in range(0, 4):
        put_l -= 1.5
        call_l += 1.0
        morning.append((f"10:{m:02d}", round(put_l, 2), round(call_l, 2)))
    for m in range(4, 12):
        put_l -= 1.0
        call_l += 1.0
        morning.append((f"10:{m:02d}", round(put_l, 2), round(call_l, 2)))
    for m in range(12, 16):
        put_l -= 0.2
        call_l += 0.2
        morning.append((f"10:{m:02d}", round(put_l, 2), round(call_l, 2)))
    _ingest_series(tracker, morning)

    ts_946 = snapshot_from_day_cumulative(DAY, "09:46", 103.5, 98.5)["timestamp_epoch"]
    s46 = tracker.public_dict(ts_946)
    assert s46["pe_ce_5m_sum"] > 0, "09:46 window should stay net positive PE-CE flow"

    ts_955 = snapshot_from_day_cumulative(DAY, "09:55", 96.0, 102.5)["timestamp_epoch"]
    s55 = tracker.public_dict(ts_955)
    assert s55["pe_ce_5m_sum"] < 0, "09:55 should flip 5m sum negative"

    ts_1007 = snapshot_from_day_cumulative(DAY, "10:07", 77.0, 112.0)["timestamp_epoch"]
    s07 = tracker.public_dict(ts_1007)
    assert s07["pe_ce_5m_sum"] < -10.0, "10:07 should breach -10L 5m PE-CE sum"
    assert s07["state"] in ("BEARISH_ROLLOVER", "CAUTION_BEAR")

    ts_1011 = snapshot_from_day_cumulative(DAY, "10:11", 69.0, 116.0)["timestamp_epoch"]
    s11 = tracker.public_dict(ts_1011)
    assert s11["neg_streak_polls"] >= 8, "10:04–10:11 should show 8+ consecutive negative poll deltas"


def test_duplicate_timestamp_ignored():
    tracker = _tracker()
    snap = snapshot_from_day_cumulative(DAY, "09:40", 50.0, 48.0)
    assert tracker.ingest_snapshot(snap) is True
    assert tracker.ingest_snapshot(dict(snap)) is False
    assert tracker.public_dict(snap["timestamp_epoch"])["poll_count"] == 1


def test_log_only_never_blocks():
    tracker = _tracker()
    _ingest_series(
        tracker,
        [("15:00", 80.0, 100.0), ("15:01", 70.0, 105.0), ("15:02", 60.0, 110.0)],
    )
    ts = snapshot_from_day_cumulative(DAY, "15:02", 60.0, 110.0)["timestamp_epoch"]
    pub = tracker.public_dict(ts)
    assert pub["mode"] == "log_only"
    assert pub["blocked"] is False


def test_dec30_afternoon_window_ingests():
    tracker = _tracker()
    afternoon = [
        ("15:00", 200.0, 180.0, 12.5),
        ("15:05", 198.0, 182.0, 12.0),
        ("15:10", 196.0, 184.0, 11.5),
        ("15:15", 194.0, 186.0, 11.0),
        ("15:20", 192.0, 188.0, 10.5),
        ("15:25", 190.0, 190.0, 10.0),
        ("15:29", 189.0, 191.0, 9.8),
    ]
    _ingest_series(tracker, afternoon)
    ts = snapshot_from_day_cumulative(DAY, "15:29", 189.0, 191.0, fut_lakh=9.8)["timestamp_epoch"]
    pub = tracker.public_dict(ts)
    assert pub["poll_count"] == 7
    assert pub["fut_oi_day"] == 9.8