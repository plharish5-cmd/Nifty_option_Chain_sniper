"""15m 8 EMA Prototype exits: +40 lock, green-low / red-high spot TSL (not 1HR lane)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

LOCK_PTS = 40.0
SL_PTS = 40.0


@dataclass
class Proto15mExitTick:
    should_close: bool = False
    exit_reason: str = ""
    profit_40_locked: bool = False
    spot_40_reached: bool = False
    option_40_reached: bool = False
    spot_mfe_pts: float = 0.0
    option_mfe_pts: float = 0.0
    highest_ltp: float = 0.0
    tsl_spot: Optional[float] = None
    tsl_source: str = ""
    tsl_bar_ts: int = 0


def _spot_gain(is_long: bool, spot_entry: float, spot_idx: float) -> float:
    if spot_entry <= 0 or spot_idx <= 0:
        return 0.0
    return float(spot_idx - spot_entry) if is_long else float(spot_entry - spot_idx)


def _is_green_bar(bar: Dict[str, Any]) -> bool:
    try:
        return float(bar["close"]) > float(bar["open"])
    except (KeyError, TypeError, ValueError):
        return False


def _is_red_bar(bar: Dict[str, Any]) -> bool:
    try:
        return float(bar["close"]) < float(bar["open"])
    except (KeyError, TypeError, ValueError):
        return False


def _ratchet_tsl_from_bar(
    *,
    is_long: bool,
    spot_entry: float,
    spot_40_reached: bool,
    tsl_spot: Optional[float],
    bar: Dict[str, Any],
) -> tuple[Optional[float], str]:
  if not bar:
      return tsl_spot, ""
  if is_long:
      if not _is_green_bar(bar):
          return tsl_spot, ""
      try:
          low = float(bar["low"])
      except (KeyError, TypeError, ValueError):
          return tsl_spot, ""
      if low <= spot_entry:
          return tsl_spot, ""
      if spot_40_reached and low < spot_entry + LOCK_PTS:
          return tsl_spot, ""
      if tsl_spot is None or low > tsl_spot:
          return low, "GREEN_LOW"
      return tsl_spot, "GREEN_LOW" if tsl_spot is not None else ""
  if not _is_red_bar(bar):
      return tsl_spot, ""
  try:
      high = float(bar["high"])
  except (KeyError, TypeError, ValueError):
      return tsl_spot, ""
  if high >= spot_entry:
      return tsl_spot, ""
  if spot_40_reached and high > spot_entry - LOCK_PTS:
      return tsl_spot, ""
  if tsl_spot is None or high < tsl_spot:
      return high, "RED_HIGH"
  return tsl_spot, "RED_HIGH" if tsl_spot is not None else ""


def proto15m_exit_tick(
    *,
    is_long: bool,
    entry: float,
    ltp: float,
    spot_entry: float,
    spot_idx: float,
    profit_40_locked: bool,
    spot_40_reached: bool,
    option_40_reached: bool,
    spot_mfe_pts: float,
    option_mfe_pts: float,
    highest_ltp: float,
    tsl_spot: Optional[float],
    tsl_source: str,
    bar: Optional[Dict[str, Any]],
    apply_bar: bool,
    enable_candle_trail: bool = True,
) -> Proto15mExitTick:
    out = Proto15mExitTick(
        profit_40_locked=bool(profit_40_locked),
        spot_40_reached=bool(spot_40_reached),
        option_40_reached=bool(option_40_reached),
        spot_mfe_pts=max(float(spot_mfe_pts or 0.0), _spot_gain(is_long, spot_entry, spot_idx)),
        highest_ltp=max(float(highest_ltp or entry), float(ltp or entry)),
        tsl_spot=tsl_spot,
        tsl_source=str(tsl_source or ""),
    )
    out.option_mfe_pts = max(float(option_mfe_pts or 0.0), out.highest_ltp - entry)

    if entry <= 0 or ltp <= 0 or spot_entry <= 0 or spot_idx <= 0:
        return out

    spot_gain_now = _spot_gain(is_long, spot_entry, spot_idx)
    opt_gain_now = out.highest_ltp - entry

    if spot_gain_now >= LOCK_PTS or out.spot_mfe_pts >= LOCK_PTS:
        out.spot_40_reached = True
    if opt_gain_now >= LOCK_PTS or out.option_mfe_pts >= LOCK_PTS:
        out.option_40_reached = True
    if out.spot_40_reached or out.option_40_reached:
        out.profit_40_locked = True

    if not out.profit_40_locked:
        if is_long and spot_idx <= spot_entry - SL_PTS:
            out.should_close = True
            out.exit_reason = "SPOT_SL_HIT"
            return out
        if (not is_long) and spot_idx >= spot_entry + SL_PTS:
            out.should_close = True
            out.exit_reason = "SPOT_SL_HIT"
            return out
        if ltp <= entry - SL_PTS:
            out.should_close = True
            out.exit_reason = "OPTION_SL_HIT"
            return out
        return out

    new_tsl, new_src = out.tsl_spot, out.tsl_source
    if enable_candle_trail and apply_bar and bar is not None:
        new_tsl, src = _ratchet_tsl_from_bar(
            is_long=is_long,
            spot_entry=spot_entry,
            spot_40_reached=out.spot_40_reached,
            tsl_spot=out.tsl_spot,
            bar=bar,
        )
        if src:
            out.tsl_spot = new_tsl
            out.tsl_source = src
        if bar.get("ts") is not None:
            out.tsl_bar_ts = int(bar["ts"])

    if enable_candle_trail and out.tsl_spot is not None:
        if is_long and spot_idx <= float(out.tsl_spot):
            out.should_close = True
            out.exit_reason = "GREEN_LOW_TSL_HIT"
            return out
        if (not is_long) and spot_idx >= float(out.tsl_spot):
            out.should_close = True
            out.exit_reason = "RED_HIGH_TSL_HIT"
            return out

    if out.spot_40_reached:
        if is_long and spot_idx <= spot_entry + LOCK_PTS:
            out.should_close = True
            out.exit_reason = "SPOT_40PT_PROFIT_LOCK_HIT"
            return out
        if (not is_long) and spot_idx >= spot_entry - LOCK_PTS:
            out.should_close = True
            out.exit_reason = "SPOT_40PT_PROFIT_LOCK_HIT"
            return out

    if out.option_40_reached and out.tsl_source not in ("GREEN_LOW", "RED_HIGH"):
        if ltp <= entry + LOCK_PTS:
            out.should_close = True
            out.exit_reason = "OPTION_40PT_PROFIT_LOCK_HIT"
            return out

    return out


def proto15m_status_line(tick: Proto15mExitTick) -> str:
    if tick.tsl_spot is not None:
        return f"TSL @ {float(tick.tsl_spot):.1f}"
    if tick.profit_40_locked:
        return "+40 Pt profit lock armed"
    return "Pre-lock 40pt SL (spot or option)"