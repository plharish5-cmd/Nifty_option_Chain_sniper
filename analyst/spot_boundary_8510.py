"""15m bar-boundary spot heartbeat helpers (v266 feed reliability)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# WebSocket spot older than this triggers REST keepalive (seconds).
SPOT_WS_STALE_SEC = 2.5
# Aggressive refresh inside boundary window (:58–:05 around each 15m close).
BOUNDARY_WS_STALE_SEC = 1.0


def in_15m_bar_boundary_window(now: Optional[datetime] = None) -> bool:
    """True during :58–:05 around each 15-minute NSE bar boundary."""
    now = now or datetime.now(IST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    m, s = now.minute, now.second
    if m % 15 == 14 and s >= 58:
        return True
    if m % 15 == 0 and s <= 5:
        return True
    return False


def spot_keepalive_max_age_sec(now: Optional[datetime] = None) -> float:
    return BOUNDARY_WS_STALE_SEC if in_15m_bar_boundary_window(now) else SPOT_WS_STALE_SEC


def boundary_tick_confirms_bar_roll(now: Optional[datetime] = None) -> bool:
    """True when a spot tick falls in the :58–:05 heartbeat around a 15m boundary."""
    return in_15m_bar_boundary_window(now)