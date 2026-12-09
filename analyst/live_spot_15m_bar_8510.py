"""Live 15m NIFTY spot bar from WebSocket ticks (intrabar high/low + prompt bar close)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


@dataclass
class LiveSpot15mBarTracker:
    """Tracks forming 15m OHLC from every spot tick (not loop snapshots only)."""

    _open_ts: int = 0
    _high: float = 0.0
    _low: float = 0.0
    _last_price: float = 0.0
    _pending_closed_open_ts: List[int] = field(default_factory=list)
    _boundary_confirmed: bool = False

    def on_tick(self, price: float, now: Optional[datetime] = None) -> None:
        from analyst.ema8_prototype_8510 import current_nse_15m_open_ts

        px = float(price or 0.0)
        if px <= 0:
            return
        now = now or datetime.now(IST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
        open_ts = int(current_nse_15m_open_ts(now))
        if open_ts != self._open_ts:
            if self._open_ts > 0 and self._last_price > 0:
                self._pending_closed_open_ts.append(int(self._open_ts))
            self._open_ts = open_ts
            self._high = self._low = px
        else:
            self._high = max(self._high, px)
            self._low = min(self._low, px)
        self._last_price = px
        from analyst.spot_boundary_8510 import boundary_tick_confirms_bar_roll

        self._boundary_confirmed = boundary_tick_confirms_bar_roll(now)

    def intrabar_range(self) -> Tuple[float, float]:
        if self._high > 0 and self._low > 0:
            return self._high, self._low
        if self._last_price > 0:
            return self._last_price, self._last_price
        return 0.0, 0.0

    def consume_closed_bar_open_ts(self) -> List[int]:
        """15m bar open timestamps that just rolled (for arm-flip eval without REST lag)."""
        if not self._pending_closed_open_ts:
            return []
        out = sorted(set(int(x) for x in self._pending_closed_open_ts if x > 0))
        self._pending_closed_open_ts.clear()
        return out

    def live_bar_high_low_for_forming(self, spot: float) -> Tuple[Optional[float], Optional[float]]:
        hi, lo = self.intrabar_range()
        if hi <= 0:
            return None, None
        return max(hi, float(spot)), min(lo, float(spot))