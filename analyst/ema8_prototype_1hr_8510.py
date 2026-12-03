"""
8 EMA Prototype — standalone lane (NOT Stage 2/3, NOT crossover, NOT FLAGSHIP).

1H Nifty spot · close cross → arm → re-touch dynamic 8 EMA (30s refresh) → entry on touch.
"""
from __future__ import annotations

import logging
from datetime import datetime, time as dtime
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from analyst.mj_sir_stage_reversal_8510 import _idx_abs
from analyst.nse_spot_candles_8510 import ema4_ema8

log = logging.getLogger("ema8_prototype_1hr_8510")

SPEC_TAG = "EMA8_PROTOTYPE_1HR"
SID_LONG = "EMA8_PROTOTYPE_1HR_LONG"
SID_SHORT = "EMA8_PROTOTYPE_1HR_SHORT"

DEFAULT_CFG: Dict[str, Any] = {
    "enabled": False,
    "execution_mode": "LIVE_ALLOWED",
    "touch_tol_pts": 3.0,
    "touch_tol_slow_pts": 0.0,
    "slow_market_exact_line": False,
    "target_pts": 40.0,
    "sl_pts": 100.0,
    "sl_mode": "100_LESSER",
    "gtt_target_pct": 50,
    # Legacy 15m-style trail disabled for 1HR lane — exits use GTT / 100pt SL / C2C +4pt.
    "trail_after_target_enabled": False,
    "trail_trigger_pts": 40.0,
    "trail_move_to_breakeven": True,
    # Owner (27 Nov 2026): after +40, trail ONLY on confirming-colour candles —
    # green-candle low for CE, red-candle high for PE (Rule D). OFF = trail every candle.
    "trail_confirming_color_only": True,
    # Owner: square the Prototype off at 15:15 (the rest of the desk may differ).
    "square_off_time": "15:20",
    "e8_refresh_seconds": 3.0,        # live: the 8 EMA and the touch are checked this often (owner, 12 Nov: "as soon as it touches")
    "backtest_tick_seconds": 30.0,    # backtest/replay grid inside a 1H bar (1-minute data cannot be read finer than this honestly)
    "min_option_premium_inr": 200.0,
    "min_option_premium_floor_inr": 150.0,
    "ribbon_filter_enabled": False,
    "ribbon_max_pts": 3.0,
    "ema_separation_enabled": False,
    "supertrend_enabled": False,
    "supertrend_length": 5,
    "supertrend_factor": 1.0,
    "arm_until_opposite_close": True,
    "retouch_requires_away": True,
    # Owner rules, 11 Nov 2026 (evening):
    # - price must move this far from the dynamic 8 EMA before a touch counts;
    # - after a trade closes (profit or loss) the same side is taken again on
    #   the next touch, as long as no opposite 1H close has flipped the arm.
    #   One Prototype trade open at a time.
    "away_min_pts": 2.0,
    "reentry_same_side": True,
    # Re-entry is for PROFIT exits only. A stop-loss (spot or option) cancels
    # that side: its arm is removed and it cannot arm again until a 1H close
    # has armed the opposite side. An opposite 1H close does the same.
    "reentry_after_stop_loss": False,
    # cross_only (default): arm only on 1H close *cross* of 8 EMA.
    # any_close: arm when unarmed and completed 1H close is on that side of 8 EMA (no prior-side required).
    "arm_mode": "cross_only",
    # No entry before this time (owner: 09:30 for now).
    "no_entry_before_hm": "09:30",
    # PLACEHOLDER — not built. A later feed (CE/PE change in OI, total change
    # in OI) will write proto_state["oi_bias"] = "CE" or "PE"; when this is ON
    # only that side is traded. OFF, or no bias written: no effect.
    "oi_direction_filter_enabled": False,
    # No new entry from the desk's square-off time: a trade opened then would
    # be closed by the 15:20 rule on the next pass.
    "no_entry_from_hm": "14:30",
    "last_entry_hhmm": "14:30",
    "live_trade_enabled": True,
    "checklist_enabled": True,
    "tier2_min_pass": 4,
    "target_mode": "40",
    "profit_lock_pts": 40.0,
    "real_profit_stop_enabled": True,
    "real_profit_stop_pts": 40,
    "real_loss_stop_enabled": True,
    "real_loss_stop_pts": 100,
    "oi_filters": {
        "mode": "log_only",
        "rule": "all_agree",
        "neutral_blocks": False,
        "max_age_sec": 420.0,
        "switches": {
            "writer_flow": False,
            "price_oi": False,
            "total_oi": False,
            "fresh_oi": False,
            "volume_oi": False,
        },
        "momentum": {
            "window_min": 10,
            "sig_min": 0.15,
            "sig_extreme": 0.30,
            "require_cumd_confirm": False,
            "require_volume_confirm": False,
            "require_price_confirm": False,
        },
    },
}


def get_effective_touch_tolerance(cfg: Dict[str, Any]) -> float:
    """Return touch tolerance in points (3.0 default, 0.0 when slow market exact line is ON)."""
    if bool(cfg.get("slow_market_exact_line", False)):
        return float(cfg.get("touch_tol_slow_pts", 0.0) or 0.0)
    return float(cfg.get("touch_tol_pts", 3.0) or 3.0)


def live_spot_within_touch_tolerance(spot: float, e8_val: float, tol: float) -> bool:
    """Orders fill at live spot — wicks inside the 1H bar cannot count as entry if spot is far away."""
    return abs(float(spot) - float(e8_val)) <= max(0.0, float(tol)) + 1e-6


def load_ema8_prototype_1hr_cfg(scanner_cfg: Dict[str, Any]) -> Dict[str, Any]:
    from analyst.proto_oi_filters_8510 import DEFAULT_OI_FILTERS, load_oi_filters_cfg

    out = dict(DEFAULT_CFG)
    block = scanner_cfg.get("ema8_prototype_1hr")
    if isinstance(block, dict):
        out.update({k: v for k, v in block.items() if k != "oi_filters"})
        if isinstance(block.get("oi_filters"), dict):
            merged = dict(DEFAULT_OI_FILTERS)
            merged.update(block["oi_filters"])
            if isinstance(block["oi_filters"].get("switches"), dict):
                merged["switches"] = {**DEFAULT_OI_FILTERS["switches"], **block["oi_filters"]["switches"]}
            out["oi_filters"] = merged
    out["oi_filters"] = load_oi_filters_cfg(out)
    return out


def _execution_mode_labels(cfg: Dict[str, Any]) -> Tuple[bool, str]:
    mode = str(cfg.get("execution_mode", "LIVE_ALLOWED")).upper()
    paper_only = mode not in ("LIVE_ALLOWED", "LIVE", "REAL")
    label = "PAPER_ONLY" if paper_only else "LIVE_ALLOWED"
    return paper_only, label


def apply_forming_bar_to_b1h(
    b15: pd.DataFrame,
    *,
    bar_ci: int,
    live_spot: float,
    form_high: Optional[float] = None,
    form_low: Optional[float] = None,
) -> pd.DataFrame:
    """Copy of b15 with forming bar OHLC patched (30s live spot / replay ticks)."""
    work = b15.copy()
    n = len(work)
    i = _idx_abs(bar_ci, n)
    work.iat[i, work.columns.get_loc("close")] = float(live_spot)
    cur_h = float(form_high) if form_high is not None else float(work.iat[i, work.columns.get_loc("high")])
    cur_l = float(form_low) if form_low is not None else float(work.iat[i, work.columns.get_loc("low")])
    work.iat[i, work.columns.get_loc("high")] = max(cur_h, float(live_spot))
    work.iat[i, work.columns.get_loc("low")] = min(cur_l, float(live_spot))
    return work


def compute_dynamic_emas_on_bar(
    b15: pd.DataFrame,
    *,
    bar_ci: int,
    live_spot: float,
    form_high: Optional[float] = None,
    form_low: Optional[float] = None,
) -> Tuple[float, float, float, float]:
    """EMA(4/8) with forming bar close = live spot (Dhan/TV style, adjust=False)."""
    work = apply_forming_bar_to_b1h(
        b15, bar_ci=bar_ci, live_spot=live_spot, form_high=form_high, form_low=form_low
    )
    n = len(work)
    i = _idx_abs(bar_ci, n)
    e4, e8 = ema4_ema8(work["close"])
    return (
        float(e4.iloc[i]),
        float(e8.iloc[i]),
        float(work["high"].iloc[i]),
        float(work["low"].iloc[i]),
    )


def forming_ohlc_from_1m(
    day_1m: pd.DataFrame,
    *,
    bar_open_ts: int,
    tick_ts: int,
    completed_only: bool = False,
) -> Tuple[float, float, float]:
    """High/low/close of the forming 1H bar from 1m candles up to tick_ts.

    A 1-minute candle is stamped with the minute it OPENS. Live, the newest
    row is the minute in progress and reading it is real-time data. In a
    backtest that same row already holds the minute's final high, low and
    close, so reading it at tick_ts looks up to 60 seconds into the future.
    completed_only=True reads a candle only once its minute is over
    (ts + 60 <= tick_ts); backtests must pass it.
    """
    if day_1m is None or day_1m.empty:
        return 0.0, 0.0, 0.0
    edge = int(tick_ts) - 60 if completed_only else int(tick_ts)
    w = day_1m[(day_1m["ts"] >= int(bar_open_ts)) & (day_1m["ts"] <= edge)]
    if w.empty:
        prior = day_1m[day_1m["ts"] <= edge]
        if prior.empty:
            return 0.0, 0.0, 0.0
        row = prior.iloc[-1]
        c = float(row["close"])
        return c, c, c
    hi = float(w["high"].max())
    lo = float(w["low"].min())
    spot = float(w.iloc[-1]["close"])
    return hi, lo, spot


def intrabar_tick_timestamps(bar_open_ts: int, refresh_seconds: float = 30.0) -> List[int]:
    """30s grid inside a 15m NSE bar (bar_open_ts … bar_open+900)."""
    step = max(5, int(refresh_seconds))
    end = int(bar_open_ts) + 900
    ticks: List[int] = []
    t = int(bar_open_ts) + step
    while t <= end:
        ticks.append(t)
        t += step
    return ticks


def supertrend_last(
    b15: pd.DataFrame,
    *,
    length: int = 5,
    factor: float = 1.0,
    bar_ci: int = -1,
) -> Tuple[float, str]:
    """SuperTrend (ATR length, factor) — returns (line, direction UP/DOWN)."""
    n = len(b15)
    if n < length + 2:
        return 0.0, "NEUTRAL"
    i = _idx_abs(bar_ci, n)
    high = b15["high"].astype(float)
    low = b15["low"].astype(float)
    close = b15["close"].astype(float)
    tr = pd.concat(
        [(high - low), (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1.0 / max(1, length), adjust=False).mean()
    hl2 = (high + low) / 2.0
    upper = hl2 + factor * atr
    lower = hl2 - factor * atr
    st = np.zeros(n)
    direction = np.ones(n)
    for j in range(1, n):
        if close.iloc[j] > upper.iloc[j - 1]:
            direction[j] = 1
        elif close.iloc[j] < lower.iloc[j - 1]:
            direction[j] = -1
        else:
            direction[j] = direction[j - 1]
        if direction[j] == 1:
            st[j] = max(lower.iloc[j], st[j - 1] if j > 0 else lower.iloc[j])
        else:
            st[j] = min(upper.iloc[j], st[j - 1] if j > 0 else upper.iloc[j])
    di = "UP" if direction[i] >= 0 else "DOWN"
    return float(st[i]), di


def _ribbon_blocks(e4: float, e8: float, cfg: Dict[str, Any]) -> bool:
    if not bool(cfg.get("ribbon_filter_enabled", False)):
        return False
    max_pts = float(cfg.get("ribbon_max_pts", 3.0))
    return abs(e4 - e8) <= max_pts


def _separation_blocks(bullish: bool, e4: float, e8: float, cfg: Dict[str, Any]) -> bool:
    if not bool(cfg.get("ema_separation_enabled", False)):
        return False
    if bullish:
        return e4 <= e8
    return e4 >= e8


def _supertrend_blocks(
    bullish: bool,
    b15: pd.DataFrame,
    cfg: Dict[str, Any],
    bar_ci: int,
    *,
    live_spot: Optional[float] = None,
    form_high: Optional[float] = None,
    form_low: Optional[float] = None,
) -> bool:
    if not bool(cfg.get("supertrend_enabled", False)):
        return False
    length = int(cfg.get("supertrend_length", 5))
    factor = float(cfg.get("supertrend_factor", 1.0))
    frame = (
        apply_forming_bar_to_b1h(
            b15, bar_ci=bar_ci, live_spot=float(live_spot), form_high=form_high, form_low=form_low
        )
        if live_spot is not None and live_spot > 0
        else b15
    )
    _line, di = supertrend_last(frame, length=length, factor=factor, bar_ci=bar_ci)
    if bullish:
        return di != "UP"
    return di != "DOWN"


def _status(
    state: str,
    *,
    phase: str = "",
    armed: bool = False,
    block_reason: str = "",
    direction: str = "",
    extra: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    paper_only, exec_label = _execution_mode_labels(cfg or DEFAULT_CFG)
    row = {
        "name": "8 EMA Prototype",
        "state": state,
        "phase": phase,
        "armed": armed,
        "block_reason": block_reason,
        "mj_no_trade": block_reason or "",
        "direction": direction,
        "spec": SPEC_TAG,
        "execution_mode": exec_label,
        "paper_only_lane": paper_only,
    }
    if cfg:
        row.update(
            {
                "ribbon_filter_enabled": bool(cfg.get("ribbon_filter_enabled", False)),
                "ema_separation_enabled": bool(cfg.get("ema_separation_enabled", False)),
                "supertrend_enabled": bool(cfg.get("supertrend_enabled", False)),
                "supertrend_length": int(cfg.get("supertrend_length", 5)),
                "supertrend_factor": float(cfg.get("supertrend_factor", 1.0)),
                "retouch_requires_away": bool(cfg.get("retouch_requires_away", True)),
                "slow_market_exact_line": bool(cfg.get("slow_market_exact_line", False)),
                "touch_tol_pts": float(cfg.get("touch_tol_pts", 3.0)),
                "touch_tol_slow_pts": float(cfg.get("touch_tol_slow_pts", 0.0)),
                "effective_touch_tol_pts": get_effective_touch_tolerance(cfg),
            }
        )
    if extra:
        row.update(extra)
    return row


def _close_crossed_above(
    prev_c: float, prev_e8: float, c: float, e8: float, open_p: Optional[float] = None
) -> bool:
    if prev_c <= prev_e8 and c > e8:
        return True
    if open_p is not None and open_p <= e8 and c > e8:
        return True
    return False


def _close_crossed_below(
    prev_c: float, prev_e8: float, c: float, e8: float, open_p: Optional[float] = None
) -> bool:
    if prev_c >= prev_e8 and c < e8:
        return True
    if open_p is not None and open_p >= e8 and c < e8:
        return True
    return False


ARM_MODES = frozenset({"cross_only", "any_close"})


def normalize_arm_mode(cfg: Dict[str, Any]) -> str:
    """Return validated arm_mode; unknown values fall back to cross_only (shipped default)."""
    raw = str((cfg or {}).get("arm_mode") or "cross_only").lower().replace("-", "_")
    if raw in ("crossonly", "cross"):
        return "cross_only"
    if raw in ("anyclose", "any"):
        return "any_close"
    return raw if raw in ARM_MODES else "cross_only"


def bar_close_arm_triggers(
    cfg: Dict[str, Any],
    *,
    prev_c: float,
    prev_e8: float,
    c: float,
    e8: float,
    open_p: Optional[float] = None,
) -> Tuple[bool, bool]:
    """(bull_arm_signal, bear_arm_signal) at completed 1H close — respects arm_mode."""
    if normalize_arm_mode(cfg) == "any_close":
        return c > e8, c < e8
    return (
        _close_crossed_above(prev_c, prev_e8, c, e8, open_p),
        _close_crossed_below(prev_c, prev_e8, c, e8, open_p),
    )


def _touch_retest(*, bullish: bool, low: float, high: float, e8: float, tol: float) -> bool:
    """Price bar must bracket the 8 EMA line (within tol), not merely trade on one side."""
    band_lo = e8 - tol
    band_hi = e8 + tol
    if bullish:
        return low <= band_hi and high >= band_lo
    return high >= band_lo and low <= band_hi


def check_retouch(
    arm: Dict[str, Any],
    *,
    bullish: bool,
    e8_val: float,
    tol: float,
    spot: float,
    tick_high: Optional[float] = None,
    tick_low: Optional[float] = None,
    retouch_requires_away: bool = True,
    candle_high: Optional[float] = None,
    candle_low: Optional[float] = None,
    away_pts: Optional[float] = None,
) -> bool:
    """Evaluates whether price retouches dynamic 8 EMA from the correct side.

    away_pts is how far price must first move from the line (defaults to tol
    for callers that do not pass it). The tick that first sees "away" never
    also counts as the touch: within one tick the order of its high and low
    is unknown, so the return to the line has to be seen on a later tick.

    If retouch_requires_away is True:
      - Price must have moved away from dynamic 8 EMA:
        For CE (bullish): tick_high > dynamic_e8 + tol
        For PE (bearish): tick_low < dynamic_e8 - tol
      - Retouch fires only when away_seen is True and:
        For CE (bullish): tick_low <= dynamic_e8 + tol
        For PE (bearish): tick_high >= dynamic_e8 - tol
    If retouch_requires_away is False:
      - Uses legacy overlap check on candle_high and candle_low (or tick).
    Entry always requires live spot within tol of dynamic 8 EMA (orders execute at spot).
    """
    if not retouch_requires_away:
        lo = candle_low if candle_low is not None else (tick_low if tick_low is not None else spot)
        hi = candle_high if candle_high is not None else (tick_high if tick_high is not None else spot)
        touched = _touch_retest(bullish=bullish, low=lo, high=hi, e8=e8_val, tol=tol)
    else:
        chk_high = float(tick_high) if tick_high is not None else float(spot)
        chk_low = float(tick_low) if tick_low is not None else float(spot)

        away = float(tol if away_pts is None else away_pts)
        if bullish:
            if not arm.get("away_seen", False):
                if chk_high > e8_val + away:
                    arm["away_seen"] = True
                return False
            touched = chk_low <= e8_val + tol
        else:
            if not arm.get("away_seen", False):
                if chk_low < e8_val - away:
                    arm["away_seen"] = True
                return False
            touched = chk_high >= e8_val - tol

    if touched and not live_spot_within_touch_tolerance(spot, e8_val, tol):
        return False
    return touched


def current_nse_1h_open_ts(now: Optional[datetime] = None) -> int:
    """IST wall-clock floor to current 1H bucket open (09:15 anchor)."""
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    now = now or datetime.now(ist)
    if now.tzinfo is None:
        now = now.replace(tzinfo=ist)
    else:
        now = now.astimezone(ist)
    day = now.date()
    session_open = datetime.combine(day, dtime(9, 15), tzinfo=ist)
    if now < session_open:
        return int(session_open.timestamp())
    elapsed = int((now - session_open).total_seconds())
    bucket = max(0, (elapsed // 3600) * 3600)
    return int(session_open.timestamp()) + bucket


def just_closed_1h_bar_is_complete(latest_1m_ts: int, cur_1h_open_ts: int) -> bool:
    """True when the just-closed 1H bar's FINAL 1-minute candle (the :59 minute,
    ts = cur_1h_open_ts - 60) is already present, so the bar's close is real and a
    prompt-boundary arm-flip is safe.

    The just-closed bar's own minutes (09:45..09:59 for the 10:00 boundary) complete
    at the boundary and are written within seconds; only the NEXT bucket's first 1m
    candle is the ~60-90s-late one that hid the bar before the prompt-boundary fix.
    If :59 is not yet present we must NOT flip early on a stale (e.g. :58) close,
    because the slot is consumed once and an early wrong flip would never be
    corrected — so we fall back to the normal late path (strictly >= old behaviour).
    """
    return int(latest_1m_ts) >= int(cur_1h_open_ts) - 60


def resolve_prompt_boundary_forming_spot(
    live_spot: float,
    *,
    cur_1h_open_ts: int,
    latest_1m_ts: int,
    minute_close_at_59: float,
) -> Optional[float]:
    """Spot price for the synthetic forming row at a 15m boundary.

    Uses live spot when available; when telemetry is empty/stale (e.g. 429 backoff)
  but the just-closed bar's :59 minute is in the DB, fall back to that close so
    the arm-flip path is not delayed ~60-90s waiting for a fresh tick.
    """
    if not just_closed_1h_bar_is_complete(latest_1m_ts, cur_1h_open_ts):
        return None
    if live_spot > 0:
        return float(live_spot)
    if minute_close_at_59 > 0:
        return float(minute_close_at_59)
    return None


def ensure_forming_b1h_bar(
    b15: pd.DataFrame,
    *,
    bar_open_ts: int,
    live_spot: float,
) -> Tuple[pd.DataFrame, int]:
    """Append a synthetic forming 1H row when resample lags the live bucket."""
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    open_dt = pd.Timestamp(bar_open_ts, unit="s", tz=ist)
    spot = float(live_spot)
    if b15.empty:
        row = pd.DataFrame(
            {"open": [spot], "high": [spot], "low": [spot], "close": [spot], "volume": [0]},
            index=[open_dt],
        )
        return row, 0
    last_open = b15.index[-1]
    if hasattr(last_open, "tzinfo") and last_open.tzinfo is None:
        last_open = last_open.tz_localize(ist)
    if open_dt > last_open:
        extra = pd.DataFrame(
            {"open": [spot], "high": [spot], "low": [spot], "close": [spot], "volume": [0]},
            index=[open_dt],
        )
        b15 = pd.concat([b15, extra])
    return b15, -1


def prototype_trail_tick(
    *,
    is_long: bool,
    spot_entry: float,
    spot_idx: float,
    trigger_level: float,
    stop_level: float,
    armed: bool,
    bar: Optional[Dict[str, Any]] = None,
    move_to_breakeven: bool = True,
    confirming_color_only: bool = False,
) -> Tuple[float, bool, bool, str]:
    """Live "+40 then trail" tick for the Prototype. Returns (new_stop, new_armed, hit, reason).

    Owner spec (20 Nov 2026, confirmed to ChatGPT): after +40 NIFTY points, trail the previous
    COMPLETED 15-minute candle's low (CE) / high (PE), stop never loosens, and exit IMMEDIATELY the
    moment price TOUCHES the stop (not on a candle close):

    Owner update (27 Nov 2026): when `confirming_color_only` is True, ratchet ONLY on a
    confirming-colour candle — a GREEN candle's low for CE/long, a RED candle's high for
    PE/short (Rule D: Green-Candle-Low / Red-Candle-High TSL). A counter-colour candle is
    skipped; the stop holds at its prior ratchet (never loosens).
      - Pre-trigger: the fixed stop applies on the live tick; reaching `trigger_level` ARMS the trail
        and moves the stop to breakeven (entry).
      - Armed: on each NEW completed 1H `bar`, ratchet the stop to the bar's low/high (monotonic);
        then exit on the live tick the instant it touches the stop (SPOT_TRAIL_EXIT).
      - `bar` is the latest COMPLETED 15m candle, passed ONLY once per new bar (caller de-dupes by
        bar ts), else None. The tick-touch check runs every call regardless of `bar`.
    Pure; never raises on well-formed inputs.
    """
    new_stop, new_armed = float(stop_level), bool(armed)
    if not new_armed:
        # pre-trigger fixed stop (intratick)
        if (is_long and spot_idx <= stop_level) or ((not is_long) and spot_idx >= stop_level):
            return new_stop, new_armed, True, "SPOT_SL_HIT"
        # arm on reaching the trigger (the old fixed target); do NOT exit
        if (is_long and spot_idx >= trigger_level) or ((not is_long) and spot_idx <= trigger_level):
            new_armed = True
            new_stop = float(spot_entry) if move_to_breakeven else float(stop_level)
    if new_armed:
        # ratchet the stop to the prior completed 1H candle's low (long) / high (short)
        if bar is not None:
            try:
                ext = float(bar["low"]) if is_long else float(bar["high"])
            except (KeyError, TypeError, ValueError):
                ext = None
            confirming = True
            if confirming_color_only:
                try:
                    _o = float(bar["open"])
                    _c = float(bar["close"])
                    # Green (close>open) confirms a long; red (close<open) confirms a short.
                    # A doji or counter-colour candle does NOT ratchet.
                    confirming = (_c > _o) if is_long else (_c < _o)
                except (KeyError, TypeError, ValueError):
                    confirming = False  # cannot verify colour -> do not trail (stop holds)
            if ext is not None and confirming:
                new_stop = max(new_stop, ext) if is_long else min(new_stop, ext)
        # exit the INSTANT the live tick TOUCHES the stop (owner spec: touch, not close-through)
        if (is_long and spot_idx <= new_stop) or ((not is_long) and spot_idx >= new_stop):
            return new_stop, new_armed, True, "SPOT_TRAIL_EXIT"
    return new_stop, new_armed, False, ""


def prototype_spot_is_long(
    spot_entry: float,
    spot_target: float,
    *,
    strategy_id: str = "",
    symbol: str = "",
) -> bool:
    """Infer Nifty spot direction (CE long vs PE short); option side is always BUY."""
    if spot_entry > 0 and spot_target > 0:
        return spot_target > spot_entry
    sid = str(strategy_id).upper()
    sym = str(symbol).upper()
    return "LONG" in sid or sid.endswith("_LONG") or " CE" in sym or sym.endswith("CE")


def _opposite_8ema_close(open_dir: str, close: float, e8: float) -> bool:
    d = str(open_dir).upper()
    if d == "LONG":
        return close < e8
    if d == "SHORT":
        return close > e8
    return False


def _filter_blocks(
    bullish: bool,
    e4: float,
    e8: float,
    b15: pd.DataFrame,
    cfg: Dict[str, Any],
    bar_ci: int,
    *,
    live_spot: Optional[float] = None,
    form_high: Optional[float] = None,
    form_low: Optional[float] = None,
) -> str:
    if live_spot is not None and live_spot > 0:
        e4, e8, _, _ = compute_dynamic_emas_on_bar(
            b15,
            bar_ci=bar_ci,
            live_spot=float(live_spot),
            form_high=form_high,
            form_low=form_low,
        )
    if _ribbon_blocks(e4, e8, cfg):
        return "4-8 Attached (Ribbon ON)"
    if _separation_blocks(bullish, e4, e8, cfg):
        return "EMA Separation"
    if _supertrend_blocks(
        bullish,
        b15,
        cfg,
        bar_ci,
        live_spot=live_spot,
        form_high=form_high,
        form_low=form_low,
    ):
        return "SuperTrend"
    return ""


def bar_open_timestamp(b15: pd.DataFrame, i: int) -> int:
    """Extract unix timestamp of b15[i] open time."""
    n = len(b15)
    if n == 0:
        return 0
    idx = _idx_abs(i, n)
    val = b15.index[idx]
    if hasattr(val, "timestamp"):
        return int(val.timestamp())
    try:
        return int(val)
    except (ValueError, TypeError):
        return int(pd.Timestamp(val).timestamp())


def _arm_new(
    proto_state: Dict[str, Any],
    *,
    direction: str,
    cross_bar_open_ts: int,
    e8: float,
    away_seen: bool = False,
    day: str = "",
) -> None:
    proto_state["arm"] = {
        "direction": direction,
        "cross_bar_open_ts": int(cross_bar_open_ts),
        "cross_e8": float(e8),
        "away_seen": bool(away_seen),
    }


SL_FLIP_ARM_BLOCK_REASON = {
    "LONG": "LONG blocked after SL (Flip only mode)",
    "SHORT": "SHORT blocked after SL (Flip only mode)",
}


def cross_arm_blocked_by_sl(
    cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    *,
    bull_cross: bool,
    bear_cross: bool,
) -> Optional[str]:
    """When flip-only SL memory is on, same-side re-arm on a new close is blocked."""
    if bool(cfg.get("reentry_after_stop_loss", False)):
        return None
    sl_side = str(proto_state.get("sl_blocked_side") or "").upper()
    if bull_cross and sl_side == "LONG":
        return "LONG"
    if bear_cross and sl_side == "SHORT":
        return "SHORT"
    return None


def append_cross_arm_actions(
    actions: List[Dict[str, Any]],
    *,
    cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    bull_cross: bool,
    bear_cross: bool,
    cross_open_ts: int,
    e8_val: float,
    spot: float,
) -> None:
    """Emit ARM only when state actually armed; otherwise ARM_BLOCKED for flip-only SL."""
    blocked = cross_arm_blocked_by_sl(cfg, proto_state, bull_cross=bull_cross, bear_cross=bear_cross)
    if blocked:
        actions.append(
            {
                "type": "ARM_BLOCKED",
                "direction": blocked,
                "reason": SL_FLIP_ARM_BLOCK_REASON.get(blocked, f"{blocked} blocked after SL (Flip only mode)"),
                "cross_bar_open_ts": cross_open_ts,
                "dynamic_8ema": e8_val,
                "spot": spot,
            }
        )
        return
    arm = proto_state.get("arm") or {}
    arm_dir = str(arm.get("direction") or "").upper()
    if bull_cross and arm_dir == "LONG":
        actions.append(
            {
                "type": "ARM",
                "direction": "LONG",
                "cross_bar_open_ts": cross_open_ts,
                "dynamic_8ema": e8_val,
                "spot": spot,
            }
        )
    elif bear_cross and arm_dir == "SHORT":
        actions.append(
            {
                "type": "ARM",
                "direction": "SHORT",
                "cross_bar_open_ts": cross_open_ts,
                "dynamic_8ema": e8_val,
                "spot": spot,
            }
        )


def _maybe_flip_arm(
    proto_state: Dict[str, Any],
    bull_cross: bool,
    bear_cross: bool,
    cross_bar_open_ts: int,
    e8: float,
    day: str = "",
    actions: Optional[List[Dict[str, Any]]] = None,
    spot: Optional[float] = None,
) -> None:
    arm = proto_state.get("arm")
    last_dir = str(proto_state.get("last_traded_direction") or "").upper()
    # After a stop-loss that side cannot arm again; the opposite cross clears it.
    sl_side = str(proto_state.get("sl_blocked_side") or "").upper()
    if (bull_cross and sl_side == "LONG") or (bear_cross and sl_side == "SHORT"):
        return
    if (bull_cross and sl_side == "SHORT") or (bear_cross and sl_side == "LONG"):
        proto_state.pop("sl_blocked_side", None)
    if bull_cross:
        if last_dir == "LONG":
            return
        if arm and str(arm.get("direction")).upper() == "LONG":
            return
        if arm and str(arm.get("direction")).upper() == "SHORT":
            proto_state["last_flip"] = "FLIPPED_TO_LONG_ARM"
            if actions is not None:
                actions.append({"type": "FLIP", "direction": "LONG", "dynamic_8ema": e8, "spot": spot})
        proto_state.pop("last_traded_direction", None)
        _arm_new(proto_state, direction="LONG", cross_bar_open_ts=cross_bar_open_ts, e8=e8, away_seen=False, day=day)
    elif bear_cross:
        if last_dir == "SHORT":
            return
        if arm and str(arm.get("direction")).upper() == "SHORT":
            return
        if arm and str(arm.get("direction")).upper() == "LONG":
            proto_state["last_flip"] = "FLIPPED_TO_SHORT_ARM"
            if actions is not None:
                actions.append({"type": "FLIP", "direction": "SHORT", "dynamic_8ema": e8, "spot": spot})
        proto_state.pop("last_traded_direction", None)
        _arm_new(proto_state, direction="SHORT", cross_bar_open_ts=cross_bar_open_ts, e8=e8, away_seen=False, day=day)


def reentry_enabled(cfg: Dict[str, Any]) -> bool:
    return bool(cfg.get("reentry_same_side", True))


STOP_LOSS_EXIT_REASONS = ("SPOT_SL_HIT", "OPTION_SL_HIT", "BROKER_SL_FILLED")


def is_stop_loss_exit(reason: Any) -> bool:
    return str(reason or "").upper().startswith(STOP_LOSS_EXIT_REASONS)


def note_prototype_exit(proto_state: Dict[str, Any], cfg: Dict[str, Any], direction: str, reason: Any) -> bool:
    """Apply the owner's exit rule to the lane's memory. Returns True if it changed.

    Profit exit (+40 spot or option): nothing changes; the arm stays and the
    same side is taken again on the next touch.
    Stop-loss exit (-40 spot or option, or the broker stop filled): that side
    is cancelled. Its arm is removed and it stays blocked until a 1H close
    arms the opposite side.
    """
    if not is_stop_loss_exit(reason) or bool(cfg.get("reentry_after_stop_loss", False)):
        return False
    side = str(direction or "").upper()
    if side not in ("LONG", "SHORT"):
        return False
    arm = proto_state.get("arm")
    if arm and str(arm.get("direction", "")).upper() == side:
        proto_state.pop("arm", None)
    proto_state["sl_blocked_side"] = side
    return True


def _oi_filter_blocks(bullish: bool, cfg: Dict[str, Any], proto_state: Dict[str, Any]) -> bool:
    """PLACEHOLDER for the OI-based CE/PE choice. Inert unless switched on AND a bias has been written."""
    if not bool(cfg.get("oi_direction_filter_enabled", False)):
        return False
    bias = str(proto_state.get("oi_bias") or "").upper()
    if bias not in ("CE", "PE"):
        return False
    return bias != ("CE" if bullish else "PE")


def _after_entry(proto_state: Dict[str, Any], cfg: Dict[str, Any], direction: str, cross_ts: int) -> None:
    """What the lane remembers once a trade has been taken.

    Re-entry ON (owner rule): the arm stays. Price has to leave the line and
    come back again, and the open position blocks a second trade until it has
    closed. Only an opposite 1H close removes the arm.
    Re-entry OFF: one trade per cross, and the same side waits for a flip.
    """
    if reentry_enabled(cfg):
        arm = proto_state.get("arm")
        if arm is not None:
            arm["away_seen"] = False
        proto_state.pop("consumed_cross_ts", None)
        proto_state.pop("last_traded_direction", None)
    else:
        proto_state["consumed_cross_ts"] = cross_ts
        proto_state["last_traded_direction"] = direction
        proto_state.pop("arm", None)


def _hm_ist(ts: int) -> str:
    return pd.to_datetime(int(ts), unit="s", utc=True).tz_convert("Asia/Kolkata").strftime("%H:%M")


def _build_signal(
    *,
    bullish: bool,
    cfg: Dict[str, Any],
    index_price: float,
    e8_val: float,
    cross_bar_open_ts: int = 0,
    intrabar: bool = True,
    gate_meta: Optional[Callable[[str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    gate_meta = gate_meta or (lambda _k: {})
    paper_only, exec_label = _execution_mode_labels(cfg)
    sid = SID_LONG if bullish else SID_SHORT
    setup = (
        "1HR 8 EMA Prototype (Long) — retouch"
        if bullish
        else "1HR 8 EMA Prototype (Short) — retouch"
    )
    touch_mode = "LIVE_TOUCH" if intrabar else "CLOSE_BAR_TOUCH"
    return {
        "strategy_id": sid,
        "setup_name": setup,
        "direction": "LONG" if bullish else "SHORT",
        "opt_side": "CE" if bullish else "PE",
        "target_pts": float(cfg["target_pts"]),
        "sl_pts": float(cfg["sl_pts"]),
        "index_price": float(index_price),
        "spot_entry": float(index_price),
        "dynamic_e8_at_entry": round(float(e8_val), 2),
        "conviction": SPEC_TAG,
        "paper_only": paper_only,
        "ema8_prototype_paper_only": paper_only,
        "prototype_lane": True,
        "execution_mode": exec_label,
        "min_option_premium_inr": float(cfg.get("min_option_premium_inr", 200)),
        "details": (
            f"{SPEC_TAG} | {touch_mode} | cross_ts {cross_bar_open_ts} | "
            f"8EMA {e8_val:.1f} | spot {index_price:.1f}"
        ),
        **gate_meta("ema8_prototype_1hr"),
    }


def evaluate_ema8_prototype_1hr(
    b15: pd.DataFrame,
    *,
    bar_ci: int = -2,
    cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    session_day: str,
    bb_gate_active: bool = False,
    gate_meta: Optional[Callable[[str], Dict[str, Any]]] = None,
    live_spot: Optional[float] = None,
    intrabar: bool = False,
    form_high: Optional[float] = None,
    form_low: Optional[float] = None,
    tick_high: Optional[float] = None,
    tick_low: Optional[float] = None,
    now_hm: Optional[str] = None,
    board_reads: Optional[Dict[str, Dict[str, Any]]] = None,
    oi_3m_read: Optional[Dict[str, Any]] = None,
    oi_3m_feature: Optional[Dict[str, Any]] = None,
    desk8600_sources: Optional[Any] = None,
    scanner_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Closed-bar cross/flip + optional intrabar touch on dynamic 8 EMA."""
    gate_meta = gate_meta or (lambda _k: {})
    tol = get_effective_touch_tolerance(cfg)
    if reentry_enabled(cfg):
        # Memory from the one-trade-per-cross rule (possibly saved earlier in
        # the day) must not block re-entries.
        proto_state.pop("consumed_cross_ts", None)
        proto_state.pop("last_traded_direction", None)

    if session_day:
        if proto_state.get("day") != session_day:
            if not bool(cfg.get("arm_until_opposite_close", True)):
                proto_state.clear()
            proto_state["day"] = session_day

    n = len(b15)
    if n < 5:
        return [], _status(
            "SCANNING",
            phase="WAITING FOR CLOSE",
            block_reason="",
            cfg=cfg,
        )

    i = _idx_abs(bar_ci, n)
    if i < 1:
        return [], _status("SCANNING", phase="WAITING FOR CLOSE", block_reason="", cfg=cfg)

    if live_spot and live_spot > 0 and (intrabar or bar_ci == -1):
        e4_val, e8_val, high, low = compute_dynamic_emas_on_bar(
            b15,
            bar_ci=bar_ci,
            live_spot=float(live_spot),
            form_high=form_high,
            form_low=form_low,
        )
        c = float(live_spot)
        prev_i = i - 1
        prev_c = float(b15["close"].iloc[prev_i])
        _, prev_e8_s = ema4_ema8(b15["close"])
        prev_e8 = float(prev_e8_s.iloc[prev_i])
    else:
        e4_s, e8_s = ema4_ema8(b15["close"])
        c = float(b15["close"].iloc[bar_ci])
        low = float(b15["low"].iloc[bar_ci])
        high = float(b15["high"].iloc[bar_ci])
        e4_val = float(e4_s.iloc[bar_ci])
        e8_val = float(e8_s.iloc[bar_ci])
        prev_c = float(b15["close"].iloc[bar_ci - 1])
        prev_e8 = float(e8_s.iloc[bar_ci - 1])

    signals: List[Dict[str, Any]] = []
    actions: List[Dict[str, Any]] = []

    if not intrabar:
        open_pos = proto_state.get("open")
        if open_pos and _opposite_8ema_close(str(open_pos.get("direction")), c, e8_val):
            actions.append(
                {
                    "type": "SQUARE_OFF",
                    "reason": "OPPOSITE_8EMA_CLOSE",
                    "direction": str(open_pos.get("direction")).upper(),
                }
            )
            proto_state.pop("open", None)
            proto_state.pop("arm", None)

        o_bar = float(b15["open"].iloc[bar_ci]) if "open" in b15.columns else None
        bull_cross, bear_cross = bar_close_arm_triggers(
            cfg, prev_c=prev_c, prev_e8=prev_e8, c=c, e8=e8_val, open_p=o_bar
        )
        if bull_cross or bear_cross:
            proto_state.pop("last_exit_reason", None)
            if _ribbon_blocks(e4_val, e8_val, cfg):
                proto_state.pop("arm", None)
                st = _status(
                    "SCANNING",
                    phase="WAITING FOR CLOSE",
                    armed=False,
                    block_reason="4-8 Attached (Ribbon ON)",
                    cfg=cfg,
                )
                st["actions"] = actions
                return [], st
            cross_open_ts = bar_open_timestamp(b15, bar_ci)
            _maybe_flip_arm(proto_state, bull_cross, bear_cross, cross_open_ts, e8_val, session_day, actions=actions, spot=c)
            append_cross_arm_actions(
                actions,
                cfg=cfg,
                proto_state=proto_state,
                bull_cross=bull_cross,
                bear_cross=bear_cross,
                cross_open_ts=cross_open_ts,
                e8_val=e8_val,
                spot=c,
            )

    arm = proto_state.get("arm")
    if not arm:
        last_exit = proto_state.get("last_exit_reason")
        ph = f"EXITED — {last_exit}" if last_exit else "WAITING FOR CLOSE"
        br = "Opposite Close — Exited" if last_exit == "OPPOSITE_8EMA_CLOSE" else ""
        sl_blk = str(proto_state.get("sl_blocked_side") or "").upper()
        if not br and sl_blk:
            for act in reversed(actions or []):
                if isinstance(act, dict) and str(act.get("type")).upper() == "ARM_BLOCKED":
                    br = str(act.get("reason") or br)
                    break
            if not br:
                br = SL_FLIP_ARM_BLOCK_REASON.get(sl_blk, f"{sl_blk} blocked after SL (Flip only mode)")
        st = _status(
            "SCANNING",
            phase=ph,
            block_reason=br,
            cfg=cfg,
        )
        st["actions"] = actions
        return [], st

    direction = str(arm.get("direction", "")).upper()
    cross_bar_open_ts = int(arm.get("cross_bar_open_ts", 0))
    if cross_bar_open_ts == 0 and "cross_i" in arm:
        ci = int(arm["cross_i"])
        cross_bar_open_ts = bar_open_timestamp(b15, ci) if 0 <= ci < len(b15) else ci

    current_bar_open_ts = bar_open_timestamp(b15, bar_ci)
    bullish = direction == "LONG"

    # 1. No entry on crossing candle
    if current_bar_open_ts <= cross_bar_open_ts:
        last_flip = proto_state.get("last_flip")
        if last_flip == "FLIPPED_TO_LONG_ARM":
            ph = "FLIPPED TO EMA LONG"
        elif last_flip == "FLIPPED_TO_SHORT_ARM":
            ph = "FLIPPED TO EMA SHORT"
        else:
            ph = "ARMED CE" if bullish else "ARMED PE"
        st = _status(
            "ARMED",
            phase=ph,
            armed=True,
            direction=direction,
            block_reason="NO TRADE — No entry on crossing candle; wait for re-touch",
            cfg=cfg,
            extra={"dynamic_e8": round(e8_val, 2), "e8_refresh_seconds": cfg.get("e8_refresh_seconds")},
        )
        st["actions"] = actions
        return [], st

    proto_state.pop("last_flip", None)

    # 2. One entry per cross
    if proto_state.get("consumed_cross_ts") == cross_bar_open_ts:
        st = _status(
            "ARMED",
            phase="ARMED CE" if bullish else "ARMED PE",
            armed=True,
            direction=direction,
            block_reason="NO TRADE — Cross already consumed by an entry",
            cfg=cfg,
            extra={"dynamic_e8": round(e8_val, 2)},
        )
        st["actions"] = actions
        return [], st

    # 3. Position already open
    if proto_state.get("open"):
        st = _status(
            "IN_TRADE",
            phase="ENTRY",
            armed=False,
            direction=direction,
            block_reason="NO TRADE — Prototype position already open",
            cfg=cfg,
            extra={"dynamic_e8": round(e8_val, 2)},
        )
        st["actions"] = actions
        return [], st

    block = _filter_blocks(
        bullish,
        e4_val,
        e8_val,
        b15,
        cfg,
        bar_ci,
        live_spot=live_spot if intrabar else None,
        form_high=form_high if intrabar else None,
        form_low=form_low if intrabar else None,
    )
    if block:
        away_flag = bool(arm.get("away_seen", False))
        st = _status(
            "ARMED",
            phase=f"WAITING FOR RE-TOUCH (away_seen: {'YES' if away_flag else 'NO'})",
            armed=True,
            direction=direction,
            block_reason=block,
            cfg=cfg,
            extra={"dynamic_e8": round(e8_val, 2), "away_seen": away_flag},
        )
        st["actions"] = actions
        return [], st

    # (The last closed 15m candle is on the armed side by construction: a
    # close on the other side is a cross, and a cross flips the arm.)
    retouch_requires_away = bool(cfg.get("retouch_requires_away", True))
    real_spot = float(live_spot) if (live_spot is not None and live_spot > 0) else c
    touched = check_retouch(
        arm,
        bullish=bullish,
        e8_val=e8_val,
        tol=tol,
        spot=real_spot,
        tick_high=tick_high,
        tick_low=tick_low,
        retouch_requires_away=retouch_requires_away,
        candle_high=high,
        candle_low=low,
        away_pts=float(cfg.get("away_min_pts", tol)),
    )
    # No new entry from the square-off time: the touch is seen but not traded,
    # and the arm is left as it is.
    no_from = str(cfg.get("no_entry_from_hm", "15:20") or "")
    no_before = str(cfg.get("no_entry_before_hm", "09:30") or "")
    entry_hm = now_hm or (_hm_ist(current_bar_open_ts + 3600) if (not intrabar and current_bar_open_ts > 0) else "")
    hold = ""
    if touched and no_from and entry_hm and entry_hm >= no_from:
        hold = f"NO TRADE — No new entry from {no_from}"
    elif touched and no_before and entry_hm and entry_hm < no_before:
        hold = f"NO TRADE — No entry before {no_before}"
    elif touched and _oi_filter_blocks(bullish, cfg, proto_state):
        hold = "NO TRADE — OI direction filter"

    from analyst.proto_oi_filters_8510 import load_oi_filters_cfg, oi_switch_block

    oi_cfg = load_oi_filters_cfg(cfg)
    oi_would_block, oi_detail = oi_switch_block(bullish, cfg, board_reads or {})
    oi_mode = str(oi_cfg.get("mode") or "log_only").lower()
    if touched and oi_would_block and oi_mode == "block" and not hold:
        by = ", ".join(oi_detail.get("blocked_by") or []) or "oi_filters"
        hold = f"NO TRADE — 8600 OI filters ({by})"

    from analyst.oi_3m_gate_8510 import load_oi_3m_feature_cfg, oi_3m_gate_decision

    oi3_feat = oi_3m_feature if isinstance(oi_3m_feature, dict) else load_oi_3m_feature_cfg({})
    oi3_block, oi3_detail = oi_3m_gate_decision(bullish, oi3_feat, oi_3m_read)
    if touched and oi3_block and not hold:
        hold = f"NO TRADE — {oi3_detail.get('reason') or 'oi_3m gate'}"

    oi_extra = {
        "oi_filters": oi_detail,
        "oi_would_block": oi_would_block,
        "oi_3m": oi3_detail,
        "oi_3m_would_block": bool(oi3_detail.get("would_block")),
    }

    if touched and desk8600_sources is not None:
        try:
            from analyst.desk8600_lane_gating_8510 import evaluate_lane_gating

            track2 = evaluate_lane_gating("prototype", bullish, desk8600_sources, scanner_cfg)
            oi_extra["desk8600_lane_gating"] = track2
            if track2.get("blocked") and not hold:
                hold = f"NO TRADE — {track2.get('block_reason') or '8600 lane gating'}"
        except Exception:
            pass

    if hold:
        st = _status(
            "ARMED",
            phase="ARMED CE" if bullish else "ARMED PE",
            armed=True,
            direction=direction,
            block_reason=hold,
            cfg=cfg,
            extra={"dynamic_e8": round(e8_val, 2), **oi_extra},
        )
        st["actions"] = actions
        return [], st

    if touched:
        sig = _build_signal(
            bullish=bullish,
            cfg=cfg,
            index_price=real_spot,
            e8_val=e8_val,
            cross_bar_open_ts=cross_bar_open_ts,
            intrabar=intrabar,
            gate_meta=gate_meta,
        )
        if oi_would_block:
            sig["oi_filter_would_block"] = True
            sig["oi_filter_detail"] = oi_detail
        signals.append(sig)
        _after_entry(proto_state, cfg, direction, cross_bar_open_ts)
        proto_state.pop("last_flip", None)
        proto_state.pop("last_exit_reason", None)
        actions.append({"type": "RETOUCH_SEEN", "direction": direction, "dynamic_8ema": e8_val, "spot": real_spot})
        st = _status(
            "TRIGGERED",
            phase="ENTRY",
            armed=True,
            direction=direction,
            cfg=cfg,
            extra=oi_extra,
        )
        st["actions"] = actions
        return signals, st

    away_flag = bool(arm.get("away_seen", False))
    if retouch_requires_away and not away_flag:
        wait = (
            "NO TRADE — Waiting for price to move away from dynamic 8 EMA "
            f"({float(cfg.get('away_min_pts', tol)):g} pts)"
        )
    else:
        wait = "NO TRADE — Waiting for re-touch to dynamic 8 EMA"

    st = _status(
        "ARMED",
        phase=f"WAITING FOR RE-TOUCH (away_seen: {'YES' if away_flag else 'NO'})",
        armed=True,
        direction=direction,
        block_reason=wait,
        cfg=cfg,
        extra={"dynamic_e8": round(e8_val, 2), "away_seen": away_flag},
    )
    st["actions"] = actions
    return [], st


def evaluate_ema8_prototype_1hr_intrabar(
    b15: pd.DataFrame,
    live_spot: float,
    *,
    cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    session_day: str,
    gate_meta: Optional[Callable[[str], Dict[str, Any]]] = None,
    form_high: Optional[float] = None,
    form_low: Optional[float] = None,
    tick_high: Optional[float] = None,
    tick_low: Optional[float] = None,
    now_hm: Optional[str] = None,
    board_reads: Optional[Dict[str, Dict[str, Any]]] = None,
    oi_3m_read: Optional[Dict[str, Any]] = None,
    oi_3m_feature: Optional[Dict[str, Any]] = None,
    desk8600_sources: Optional[Any] = None,
    scanner_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if live_spot <= 0:
        return [], _status("SCANNING", phase="WAITING_FOR_CLOSE", cfg=cfg)
    return evaluate_ema8_prototype_1hr(
        b15,
        bar_ci=-1,
        cfg=cfg,
        proto_state=proto_state,
        session_day=session_day,
        gate_meta=gate_meta,
        live_spot=live_spot,
        intrabar=True,
        form_high=form_high,
        form_low=form_low,
        tick_high=tick_high,
        tick_low=tick_low,
        now_hm=now_hm,
        board_reads=board_reads,
        oi_3m_read=oi_3m_read,
        oi_3m_feature=oi_3m_feature,
        desk8600_sources=desk8600_sources,
        scanner_cfg=scanner_cfg,
    )


def _proto_signal_meta(
    cfg: Dict[str, Any],
    *,
    entry_spot: float,
    entry_ts: int,
    entry_day: str,
    entry_hm: str,
    e8: float,
    cross_bar_open_ts: int = 0,
) -> Dict[str, Any]:
    return {
        "ema8_prototype_1hr": True,
        "prototype_paper_only": _execution_mode_labels(cfg)[0],
        "flagship": False,
        "sr_levels": {},
        "bollinger_applied": False,
        "entry_spot": entry_spot,
        "entry_ts": entry_ts,
        "entry_day": entry_day,
        "entry_hm": entry_hm,
        "dynamic_e8_at_entry": round(e8, 2),
        "intrabar_30s": True,
        "exit_on_opposite_8ema_close": True,
        "cross_bar_open_ts": cross_bar_open_ts,
    }


def backtest_ema8_prototype_1hr_at_bar(
    bars: List[Dict[str, Any]],
    idx: int,
    proto_state: Dict[str, Any],
    scanner_cfg: Dict[str, Any],
    *,
    bb_gate_active: bool = True,
    b15_df: Optional[pd.DataFrame] = None,
    day_1m: Optional[pd.DataFrame] = None,
    market_db: Any = None,
) -> List[Tuple[str, str, str, float, float, Dict[str, Any]]]:
    """Historical step — 1H close cross + 30s retouch (ribbon / separation / SuperTrend on forming bar)."""
    cfg = load_ema8_prototype_1hr_cfg(scanner_cfg)
    if not cfg.get("enabled", True) or idx < 1 or idx >= len(bars):
        return []

    day_key = str(bars[idx].get("day") or "")
    if day_key and proto_state.get("day") != day_key:
        if not bool(cfg.get("arm_until_opposite_close", True)):
            proto_state.clear()
        proto_state["day"] = day_key

    b = bars[idx]
    b_prev = bars[idx - 1]
    c = float(b["close"])
    e8 = float(b["e8"])
    prev_c = float(b_prev["close"])
    prev_e8 = float(b_prev["e8"])
    tol = get_effective_touch_tolerance(cfg)
    away_pts = float(cfg.get("away_min_pts", tol))
    no_from = str(cfg.get("no_entry_from_hm", "15:20") or "")
    no_before = str(cfg.get("no_entry_before_hm", "09:30") or "")
    refresh = float(cfg.get("backtest_tick_seconds", 30.0) or 30.0)
    # With a recursive EMA (adjust=False) the value on the running candle is
    # prev + alpha * (spot - prev). SuperTrend needs the full frame, so the
    # shortcut is used only when that filter is off.
    prev_e4 = float(b_prev.get("e4") or 0.0)
    fast_ema = None
    if not bool(cfg.get("supertrend_enabled", False)) and prev_e4 > 0 and prev_e8 > 0:
        from analyst.nse_spot_candles_8510 import load_tradingview_ema_cross_config

        tv = load_tradingview_ema_cross_config()
        if not bool(tv.get("adjust", False)):
            fast_ema = (
                2.0 / (int(tv.get("fast_length", 4)) + 1.0),
                2.0 / (int(tv.get("slow_length", 8)) + 1.0),
            )
    if reentry_enabled(cfg):
        proto_state.pop("consumed_cross_ts", None)
        proto_state.pop("last_traded_direction", None)

    bar_open_ts = int(b.get("ts") or 0)
    use_intrabar = b15_df is not None and not b15_df.empty and day_1m is not None and bar_open_ts > 0

    signals: List[Tuple[str, str, str, float, float, Dict[str, Any]]] = []
    arm = proto_state.get("arm")
    has_open = bool(proto_state.get("open") or proto_state.get("bt_open"))
    if arm and not has_open:
        direction = str(arm["direction"]).upper()
        cross_ts = int(arm.get("cross_bar_open_ts", 0))
        if cross_ts == 0 and "cross_i" in arm:
            ci = int(arm["cross_i"])
            cross_ts = int(bars[ci].get("ts") or 0) if 0 <= ci < len(bars) else ci
        bullish = direction == "LONG"
        if bar_open_ts > cross_ts and proto_state.get("consumed_cross_ts") != cross_ts:
            if use_intrabar:
                bar_ci = idx
                ticks = intrabar_tick_timestamps(bar_open_ts, refresh)
                prev_tick_ts = bar_open_ts
                for tick_ts in ticks:
                    fh, fl, spot = forming_ohlc_from_1m(
                        day_1m, bar_open_ts=bar_open_ts, tick_ts=tick_ts, completed_only=True
                    )
                    if spot <= 0:
                        prev_tick_ts = tick_ts
                        continue
                    if no_from and _hm_ist(tick_ts) >= no_from:
                        break
                    if no_before and _hm_ist(tick_ts) < no_before:
                        prev_tick_ts = tick_ts
                        continue
                    # minutes that finished since the previous tick, inside this candle
                    tick_slice = day_1m[
                        (day_1m["ts"] + 60 > prev_tick_ts)
                        & (day_1m["ts"] + 60 <= tick_ts)
                        & (day_1m["ts"] >= bar_open_ts)
                    ]
                    if not tick_slice.empty:
                        tick_h = max(float(tick_slice["high"].max()), spot)
                        tick_l = min(float(tick_slice["low"].min()), spot)
                    else:
                        tick_h = tick_l = spot
                    prev_tick_ts = tick_ts

                    if fast_ema is not None:
                        # Same numbers as compute_dynamic_emas_on_bar, without
                        # rebuilding the whole EMA series on every tick.
                        e4 = prev_e4 + fast_ema[0] * (spot - prev_e4)
                        e8_tick = prev_e8 + fast_ema[1] * (spot - prev_e8)
                    else:
                        e4, e8_tick, _h, _l = compute_dynamic_emas_on_bar(
                            b15_df,
                            bar_ci=bar_ci,
                            live_spot=spot,
                            form_high=fh,
                            form_low=fl,
                        )
                    block = _filter_blocks(
                        bullish,
                        e4,
                        e8_tick,
                        b15_df,
                        cfg,
                        bar_ci,
                        live_spot=spot,
                        form_high=fh,
                        form_low=fl,
                    )
                    if block:
                        continue
                    retouch_requires_away = bool(cfg.get("retouch_requires_away", True))
                    if check_retouch(
                        arm,
                        bullish=bullish,
                        e8_val=e8_tick,
                        tol=tol,
                        spot=spot,
                        tick_high=tick_h,
                        tick_low=tick_l,
                        retouch_requires_away=retouch_requires_away,
                        candle_high=fh,
                        candle_low=fl,
                        away_pts=away_pts,
                    ):
                        from analyst.proto_oi_filters_8510 import (
                            backtest_board_reads_at,
                            load_oi_filters_cfg,
                            oi_switch_block,
                        )

                        oi_cfg = load_oi_filters_cfg(cfg)
                        if any((oi_cfg.get("switches") or {}).values()):
                            reads, _cov = backtest_board_reads_at(
                                day=day_key,
                                asof_ts=tick_ts,
                                market_db=market_db,
                                scanner_cfg=scanner_cfg,
                            )
                            oi_block, _ = oi_switch_block(bullish, cfg, reads)
                            if oi_block and str(oi_cfg.get("mode") or "").lower() == "block":
                                continue
                        from analyst.oi_3m_gate_8510 import (
                            compute_oi_3m_read,
                            load_oi_3m_feature_cfg,
                            oi_3m_gate_decision,
                        )
                        from analyst.oi_context_8510 import load_day_snapshots

                        oi3_feat = load_oi_3m_feature_cfg(scanner_cfg or {})
                        if oi3_feat.get("enabled") and (oi3_feat.get("gate") or {}).get("enabled"):
                            db_paths = [market_db] if market_db else []
                            bt_rows = load_day_snapshots(db_paths, day_key, asof_ts=tick_ts) if db_paths else []
                            gcfg = oi3_feat.get("gate") or {}
                            oi3_read = compute_oi_3m_read(
                                bt_rows,
                                float(spot),
                                day=day_key,
                                now_ts=tick_ts,
                                gate_cfg=gcfg,
                            )
                            oi3_blk, _ = oi_3m_gate_decision(bullish, oi3_feat, oi3_read)
                            if oi3_blk:
                                continue
                        tick_hm = (
                            pd.to_datetime(tick_ts, unit="s", utc=True)
                            .tz_convert("Asia/Kolkata")
                            .strftime("%H:%M:%S")
                        )
                        sid = SID_LONG if bullish else SID_SHORT
                        sname = (
                            "1HR 8 EMA Prototype (Long) — retouch"
                            if bullish
                            else "1HR 8 EMA Prototype (Short) — retouch"
                        )
                        meta = _proto_signal_meta(
                            cfg,
                            entry_spot=float(spot),
                            entry_ts=tick_ts,
                            entry_day=day_key,
                            entry_hm=str(tick_hm),
                            e8=e8_tick,
                            cross_bar_open_ts=cross_ts,
                        )
                        _after_entry(proto_state, cfg, direction, cross_ts)
                        signals.append((sid, sname, direction, float(cfg["target_pts"]), float(cfg["sl_pts"]), meta))
                        break
            else:
                e4 = float(b.get("e4") or b["close"])
                low = float(b["low"])
                high = float(b["high"])
                frame = b15_df if b15_df is not None and not b15_df.empty else pd.DataFrame(
                    {"open": [0], "high": [high], "low": [low], "close": [c]}
                )
                bar_ci = idx if b15_df is not None and idx < len(b15_df) else -1
                block = _filter_blocks(bullish, e4, e8, frame, cfg, bar_ci)
                retouch_requires_away = bool(cfg.get("retouch_requires_away", True))
                if not block and check_retouch(
                    arm,
                    bullish=bullish,
                    e8_val=e8,
                    tol=tol,
                    spot=c,
                    tick_high=high,
                    tick_low=low,
                    retouch_requires_away=retouch_requires_away,
                    candle_high=high,
                    candle_low=low,
                    away_pts=away_pts,
                ):
                    sid = SID_LONG if bullish else SID_SHORT
                    sname = "1HR 8 EMA Prototype (Long) — retouch" if bullish else "1HR 8 EMA Prototype (Short) — retouch"
                    meta = _proto_signal_meta(
                        cfg,
                        entry_spot=float(c),
                        entry_ts=bar_open_ts + 3600,
                        entry_day=day_key,
                        entry_hm=str(b.get("hm") or ""),
                        e8=e8,
                        cross_bar_open_ts=cross_ts,
                    )
                    meta["intrabar_30s"] = False
                    _after_entry(proto_state, cfg, direction, cross_ts)
                    signals.append((sid, sname, direction, float(cfg["target_pts"]), float(cfg["sl_pts"]), meta))

    # At the close of this 1H bar: check close-cross of 8 EMA to arm / flip for subsequent bars
    e4_cross = float(b.get("e4") or c)
    o_bar = float(b.get("open") or c)
    bull_cross, bear_cross = bar_close_arm_triggers(
        cfg, prev_c=prev_c, prev_e8=prev_e8, c=c, e8=e8, open_p=o_bar
    )
    if bull_cross or bear_cross:
        if _ribbon_blocks(e4_cross, e8, cfg):
            proto_state.pop("arm", None)
        else:
            _maybe_flip_arm(proto_state, bull_cross, bear_cross, bar_open_ts, e8, day_key)

    return signals
