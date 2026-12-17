"""15m closed-bar indexing for live scanner (outside ema8_prototype_8510.py)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def exclusive_15m_cutoff_ts(bar_open_ts: int) -> int:
    """Last 1m timestamp INCLUDED when evaluating the closed bar at bar_open_ts."""
    return int(bar_open_ts) + 900 - 60


def resolve_bar_ci_for_scanner(asof_15m_open_ts: Optional[int]) -> int:
    """Index into resampled 15m frame for the bar being evaluated."""
    if asof_15m_open_ts is not None:
        return -1
    return -2


def filter_1m_for_closed_15m(df, asof_15m_open_ts: Optional[int]):
    """Drop forming-bar minutes so resample ends on the requested closed 15m bar."""
    if asof_15m_open_ts is None or df is None or getattr(df, "empty", True):
        return df
    cutoff = exclusive_15m_cutoff_ts(int(asof_15m_open_ts))
    return df[df["ts"] <= cutoff].copy()


def append_prompt_boundary_forming_bar(
    backend: Any,
    b15,
    df_1m,
    *,
    now: Optional[datetime] = None,
):
    """Synthetic forming row so iloc[-2] is the just-closed 15m bar at the boundary."""
    if b15 is None or getattr(b15, "empty", True):
        return b15
    try:
        from analyst.ema8_prototype_8510 import (
            current_nse_15m_open_ts,
            ensure_forming_b15_bar,
            resolve_prompt_boundary_forming_spot,
        )

        now = now or datetime.now(IST)
        cur_open = int(current_nse_15m_open_ts(now))
        live_spot = float((getattr(backend, "cached_telemetry", None) or {}).get("spot", {}).get("price") or 0.0)
        if live_spot <= 0:
            return b15
        latest_1m_ts = int(df_1m["ts"].max()) if df_1m is not None and not df_1m.empty else 0
        ts_59 = cur_open - 60
        close_59 = 0.0
        if df_1m is not None and not df_1m.empty:
            c59 = df_1m.loc[df_1m["ts"] == ts_59, "close"]
            if not c59.empty:
                close_59 = float(c59.iloc[0])
        forming_spot = resolve_prompt_boundary_forming_spot(
            live_spot,
            cur_15m_open_ts=cur_open,
            latest_1m_ts=latest_1m_ts,
            minute_close_at_59=close_59,
        )
        if forming_spot is None or forming_spot <= 0:
            return b15
        b15_out, _ = ensure_forming_b15_bar(b15, bar_open_ts=cur_open, live_spot=forming_spot)
        return b15_out
    except Exception:
        return b15


def closed_bar_open_ts_from_b15(b15, bar_ci: int) -> Optional[int]:
    try:
        if b15 is None or len(b15) < abs(bar_ci):
            return None
        idx = b15.index[bar_ci]
        if hasattr(idx, "timestamp"):
            return int(idx.timestamp())
        return int(b15.iloc[bar_ci].get("ts"))
    except Exception:
        return None