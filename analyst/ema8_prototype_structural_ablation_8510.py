"""Structural entry filters for 15m EMA8 prototype spot replay (1y ablation)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from analyst.ema8_prototype_spot_replay_8510 import MARKET_DB, ema4_ema8, load_spot_frames
from analyst.nse_spot_candles_8510 import resample_nse_1h


@dataclass(frozen=True)
class StructuralSpec:
    config_id: int
    label: str
    htf_1h_gate: bool = False
    ribbon_min_pts: float = 0.0
    adx_min: float = 0.0
    max_losses_per_day: int = 0


STRUCTURAL_SPECS: Tuple[StructuralSpec, ...] = (
    StructuralSpec(0, "(0) Baseline"),
    StructuralSpec(1, "(1) HTF 1H Trend Gate", htf_1h_gate=True),
    StructuralSpec(2, "(2) 15m Ribbon >= 4.0 pts", ribbon_min_pts=4.0),
    StructuralSpec(3, "(3) 15m ADX(14) >= 22", adx_min=22.0),
    StructuralSpec(4, "(4) HTF + Ribbon >= 4.0", htf_1h_gate=True, ribbon_min_pts=4.0),
    StructuralSpec(5, "(5) Combined + Max 2 Losses/Day", htf_1h_gate=True, ribbon_min_pts=4.0, max_losses_per_day=2),
)


def adx14_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    up = high.diff()
    dn = -low.diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    atr = tr.ewm(alpha=1.0 / period, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=close.index).ewm(alpha=1 / period, adjust=False).mean() / atr
    minus_di = 100 * pd.Series(minus_dm, index=close.index).ewm(alpha=1 / period, adjust=False).mean() / atr
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0)
    return dx.ewm(alpha=1 / period, adjust=False).mean()


@dataclass
class SessionStructuralContext:
    bars: List[Dict[str, Any]]
    df_15m: pd.DataFrame
    day_to_1m: Dict[str, Any]
    adx_by_ts: Dict[int, float]
    h1_closed: List[Dict[str, Any]]

    @classmethod
    def build(cls, market_db: Any, session_day: str) -> SessionStructuralContext:
        df_all, df_15m, bars, _day1m = load_spot_frames(market_db, session_day)
        adx = adx14_series(df_15m["high"], df_15m["low"], df_15m["close"])
        adx_by_ts: Dict[int, float] = {}
        for i in range(len(df_15m)):
            adx_by_ts[int(df_15m.iloc[i]["ts"])] = float(adx.iloc[i])

        dt_idx = df_all.copy()
        dt_idx["dt"] = pd.to_datetime(dt_idx["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
        b1h = resample_nse_1h(dt_idx.set_index("dt"))
        h1_closed: List[Dict[str, Any]] = []
        if not b1h.empty:
            e4, e8 = ema4_ema8(b1h["close"])
            b1h = b1h.copy()
            b1h["e4"] = e4.values
            b1h["e8"] = e8.values
            from analyst.nse_spot_candles_8510 import epoch_seconds

            open_ts_arr = epoch_seconds(b1h.index)
            for i in range(len(b1h)):
                row = b1h.iloc[i]
                ots = int(open_ts_arr[i])
                h1_closed.append(
                    {
                        "close_ts": ots + 3600,
                        "open_ts": ots,
                        "close": float(row["close"]),
                        "e4": float(row["e4"]),
                        "e8": float(row["e8"]),
                    }
                )
        day_to_1m = {str(d): g for d, g in df_all.groupby("day")}
        return cls(
            bars=bars,
            df_15m=df_15m,
            day_to_1m=day_to_1m,
            adx_by_ts=adx_by_ts,
            h1_closed=h1_closed,
        )

    def last_closed_1h_before(self, entry_open_ts: int) -> Optional[Dict[str, Any]]:
        pick = None
        for row in self.h1_closed:
            if int(row["close_ts"]) <= int(entry_open_ts):
                pick = row
            else:
                break
        return pick


def structural_entry_allowed(
    spec: StructuralSpec,
    *,
    is_long: bool,
    bar: Dict[str, Any],
    ctx: SessionStructuralContext,
    session_losses: int,
) -> bool:
    if spec.config_id == 0:
        return True
    if spec.max_losses_per_day > 0 and session_losses >= spec.max_losses_per_day:
        return False
    if spec.ribbon_min_pts > 0:
        sep = abs(float(bar.get("e4") or 0) - float(bar.get("e8") or 0))
        if sep < spec.ribbon_min_pts:
            return False
    if spec.adx_min > 0:
        adx = float(ctx.adx_by_ts.get(int(bar.get("ts") or 0), 0.0))
        if adx < spec.adx_min:
            return False
    if spec.htf_1h_gate:
        h1 = ctx.last_closed_1h_before(int(bar.get("ts") or 0))
        if not h1:
            return False
        c, e4, e8 = h1["close"], h1["e4"], h1["e8"]
        if is_long:
            if not (c > e8 and e4 > e8):
                return False
        elif not (c < e8 and e4 < e8):
            return False
    return True


def spec_by_id(config_id: int) -> StructuralSpec:
    for s in STRUCTURAL_SPECS:
        if s.config_id == config_id:
            return s
    raise KeyError(config_id)