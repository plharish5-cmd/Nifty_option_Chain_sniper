"""Regression: closed 15m bar available at boundary, not one bar late."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from analyst.live_15m_closed_eval_8510 import (
    exclusive_15m_cutoff_ts,
    filter_1m_for_closed_15m,
    resolve_bar_ci_for_scanner,
)
from analyst.nse_spot_candles_8510 import resample_nse_15m

IST = ZoneInfo("Asia/Kolkata")


def test_exclusive_cutoff_excludes_forming_bucket_minute():
    open_ts = int(datetime(2026, 12, 17, 10, 30, tzinfo=IST).timestamp())
    assert exclusive_15m_cutoff_ts(open_ts) == open_ts + 840


def test_asof_cutoff_leaves_closed_bar_as_last_row():
    open_ts = int(datetime(2026, 12, 17, 10, 30, tzinfo=IST).timestamp())
    rows = []
    t = int(datetime(2026, 12, 17, 9, 15, tzinfo=IST).timestamp())
    while t <= open_ts + 900:
        rows.append({"ts": t, "open": 25000.0, "high": 25010.0, "low": 24990.0, "close": 25005.0, "volume": 1.0})
        t += 60
    df = pd.DataFrame(rows)
    trimmed = filter_1m_for_closed_15m(df, open_ts)
    assert int(trimmed["ts"].max()) == exclusive_15m_cutoff_ts(open_ts)
    trimmed["dt"] = pd.to_datetime(trimmed["ts"], unit="s", utc=True).dt.tz_convert(IST)
    b15 = resample_nse_15m(trimmed.set_index("dt"))
    assert resolve_bar_ci_for_scanner(open_ts) == -1
    closed_open = int(b15.index[-1].timestamp())
    assert closed_open == open_ts


def test_live_scan_uses_iloc_minus_two_without_asof():
    assert resolve_bar_ci_for_scanner(None) == -2