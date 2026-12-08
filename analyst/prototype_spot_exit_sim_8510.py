"""Forward-walk spot exit for 8 EMA Prototype (no backend/httpx)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd

def simulate_prototype_spot_exit(
    bars: List[Dict[str, Any]],
    start_idx: int,
    entry_spot: float,
    is_long: bool,
    sl_pts: float = 40.0,
    tgt_pts: float = 40.0,
    eod_hm: str = "15:20",
    *,
    day_1m: Optional[pd.DataFrame] = None,
    entry_ts: Optional[int] = None,
    exit_on_opposite_close: bool = True,
    trail_after_target: bool = False,
    trail_trigger_pts: Optional[float] = None,
    trail_move_to_breakeven: bool = True,
    be_lock_trigger_pts: float = 0.0,
    be_lock_offset_pts: float = 3.0,
) -> Dict[str, Any]:
    """
    exit_on_opposite_close=False gives the same 1-minute walk without rule 4,
    for Stage 2, Stage 3 and the 8 EMA Reversal (spot target / stop / 15:20).

    Forward-walk exit for 8 EMA Prototype matching Harish's specification:
    1. Exit walk starts strictly from the first completed 1m candle AFTER entry_ts (ts > entry_ts).
    2. Target (+40) and Stop (-40) checked on completed 1m candles.
    3. If single 1m candle touches BOTH target and stop -> marked AMBIGUOUS (is_ambiguous=True).
    4. Opposite 8 EMA close is checked ONLY at 15m candle closes (including entry candle's close).
    5. EOD square-off at eod_hm (15:20) closes position with reason EOD_SQUARE_OFF_15:20.
    """
    entry_day = str(bars[start_idx].get("day") or "") if 0 <= start_idx < len(bars) else ""
    entry_hm = str(bars[start_idx].get("hm") or "") if 0 <= start_idx < len(bars) else ""
    target_spot = round(entry_spot + tgt_pts, 2) if is_long else round(entry_spot - tgt_pts, 2)
    stop_spot = round(entry_spot - sl_pts, 2) if is_long else round(entry_spot + sl_pts, 2)
    # v2.0.44 Prototype "+40 then trail": the trigger point at which the fixed target stops being an
    # exit and a trailing stop takes over (default trigger = tgt_pts). Only the 1m-resolution walk
    # trails; on 15m-only data the fixed target still applies (documented). Reversal/Stage callers
    # pass trail_after_target=False and are unaffected.
    _trig_pts = float(trail_trigger_pts) if trail_trigger_pts is not None else float(tgt_pts)
    trigger_spot = round(entry_spot + _trig_pts, 2) if is_long else round(entry_spot - _trig_pts, 2)

    # 15m candle boundary map: close_ts -> 15m bar
    b15_by_close_ts: Dict[int, Dict[str, Any]] = {}
    b15_by_close_hm: Dict[str, Dict[str, Any]] = {}
    for b in bars:
        b_ts = int(b.get("ts") or 0)
        if b_ts > 0:
            c_ts = b_ts + 900
            b15_by_close_ts[c_ts] = b
            c_hm = (
                pd.to_datetime(c_ts, unit="s", utc=True)
                .tz_convert("Asia/Kolkata")
                .strftime("%H:%M")
            )
            b15_by_close_hm[c_hm] = b

    # If 1m candles are available, do the precise 1m-resolution exit walk
    if day_1m is not None and not day_1m.empty:
        threshold_ts = int(entry_ts) if (entry_ts is not None and entry_ts > 0) else int(bars[start_idx].get("ts") or 0)
        candles = day_1m[day_1m["ts"] > threshold_ts].sort_values("ts")
        checked_15m_closes = set()
        # Trail state (owner spec, confirmed 20 Nov): after +40 the stop ratchets monotonically to the
        # prior COMPLETED 15-MINUTE candle's low (long) / high (short), and the trade exits the instant
        # price TOUCHES the stop (intrabar), not on a close. _prev15_ext holds that 15m extreme; the
        # current 15m window is accumulated across the 1-minute walk and rolled over on each boundary.
        _trail_armed = False
        _trail_stop = stop_spot
        _prev15_ext: Optional[float] = None
        _cur15_key: Optional[int] = None
        _cur15_lo = float("inf")
        _cur15_hi = float("-inf")
        from analyst.ema8_prototype_risk_regime_8510 import effective_stop_spot

        _overlay = {
            "be_lock_trigger_pts": float(be_lock_trigger_pts or 0.0),
            "be_lock_offset_pts": float(be_lock_offset_pts or 3.0),
        }
        mfe_run = 0.0

        for _, row in candles.iterrows():
            m_ts = int(row["ts"])
            m_hi = float(row["high"])
            m_lo = float(row["low"])
            m_c = float(row["close"])
            try:
                m_o = float(row["open"])
            except (KeyError, TypeError, ValueError):
                m_o = m_c
            m_day = str(row.get("day") or "")
            if not m_day and m_ts > 0:
                m_day = pd.to_datetime(m_ts, unit="s", utc=True).tz_convert("Asia/Kolkata").strftime("%Y-%m-%d")
            # Roll the 15-minute window: when this 1m candle enters a new 15m bucket, the window just
            # completed becomes the trail reference (_prev15_ext).
            _bucket = (m_ts // 900) * 900
            if _cur15_key is None:
                _cur15_key = _bucket
            elif _bucket != _cur15_key:
                _prev15_ext = (_cur15_lo if is_long else _cur15_hi)
                _cur15_key = _bucket
                _cur15_lo = float("inf")
                _cur15_hi = float("-inf")
            _cur15_lo = min(_cur15_lo, m_lo)
            _cur15_hi = max(_cur15_hi, m_hi)
            if not m_day:
                m_day = entry_day

            m_hm = str(row.get("hm") or "")
            if not m_hm and m_ts > 0:
                m_hm = pd.to_datetime(m_ts, unit="s", utc=True).tz_convert("Asia/Kolkata").strftime("%H:%M")
            if not m_hm:
                m_hm = entry_hm

            # 1. EOD square-off check at 15:20
            if m_hm >= eod_hm:
                exit_spot = m_c
                pnl = round((exit_spot - entry_spot) if is_long else (entry_spot - exit_spot), 2)
                return {
                    "st_pnl_pts": pnl,
                    "fx_pnl_pts": pnl,
                    "exit_spot": exit_spot,
                    "exit_reason": f"EOD_SQUARE_OFF_{eod_hm}",
                    "trail_steps": [f"SL {int(sl_pts)}", f"EOD 15:20 {exit_spot:.1f}"],
                    "mfe_pts": max(0.0, pnl),
                    "entry_day": entry_day,
                    "entry_hm": entry_hm,
                    "exit_day": m_day,
                    "exit_hm": m_hm,
                    "exit_ts": m_ts,
                    "is_ambiguous": False,
                }

            mfe_run = max(
                mfe_run,
                (m_hi - entry_spot) if is_long else (entry_spot - m_lo),
            )
            eff_stop = effective_stop_spot(
                is_long=is_long,
                entry_spot=entry_spot,
                sl_pts=sl_pts,
                mfe_pts=mfe_run,
                overlay=_overlay,
            )

            if not trail_after_target:
                # 2. Ambiguous candle: touched both target and stop on single 1m candle
                is_amb = False
                if is_long:
                    if m_hi >= target_spot and m_lo <= eff_stop:
                        is_amb = True
                else:
                    if m_lo <= target_spot and m_hi >= eff_stop:
                        is_amb = True

                if is_amb:
                    return {
                        "st_pnl_pts": -sl_pts,
                        "fx_pnl_pts": -sl_pts,
                        "exit_spot": stop_spot,
                        "exit_reason": "AMBIGUOUS",
                        "trail_steps": [f"SL {int(sl_pts)}", "AMBIGUOUS 1m bar"],
                        "mfe_pts": tgt_pts,
                        "entry_day": entry_day,
                        "entry_hm": entry_hm,
                        "exit_day": m_day,
                        "exit_hm": m_hm,
                        "exit_ts": m_ts,
                        "is_ambiguous": True,
                    }

                # 3. Stop check on 1m candle (incl. BE lock when MFE trigger hit)
                if (is_long and m_lo <= eff_stop) or (not is_long and m_hi >= eff_stop):
                    fill = min(eff_stop, m_o) if is_long else max(eff_stop, m_o)
                    pnl_at_stop = round((fill - entry_spot) if is_long else (entry_spot - fill), 2)
                    reason = "SPOT_SL_HIT"
                    if (
                        be_lock_trigger_pts > 0
                        and mfe_run >= be_lock_trigger_pts
                        and abs(eff_stop - (entry_spot + be_lock_offset_pts if is_long else entry_spot - be_lock_offset_pts)) < 0.05
                    ):
                        reason = "BE_LOCK_HIT"
                    return {
                        "st_pnl_pts": pnl_at_stop if reason == "BE_LOCK_HIT" else -sl_pts,
                        "fx_pnl_pts": pnl_at_stop if reason == "BE_LOCK_HIT" else -sl_pts,
                        "exit_spot": round(fill, 2),
                        "exit_reason": reason,
                        "trail_steps": [f"SL {int(sl_pts)}", f"SL hit {fill:.1f}"],
                        "mfe_pts": 0.0,
                        "entry_day": entry_day,
                        "entry_hm": entry_hm,
                        "exit_day": m_day,
                        "exit_hm": m_hm,
                        "exit_ts": m_ts,
                        "is_ambiguous": False,
                    }

                # 4. Target check on 1m candle
                if (is_long and m_hi >= target_spot) or (not is_long and m_lo <= target_spot):
                    return {
                        "st_pnl_pts": tgt_pts,
                        "fx_pnl_pts": tgt_pts,
                        "exit_spot": target_spot,
                        "exit_reason": "SPOT_TARGET_HIT",
                        "trail_steps": [f"SL {int(sl_pts)}", f"Target hit {target_spot:.1f}"],
                        "mfe_pts": tgt_pts,
                        "entry_day": entry_day,
                        "entry_hm": entry_hm,
                        "exit_day": m_day,
                        "exit_hm": m_hm,
                        "exit_ts": m_ts,
                        "is_ambiguous": False,
                    }
            else:
                # v2.0.44 trail: +40 is the TRIGGER, not the exit.
                # Pre-arm: the fixed -40 stop still protects (intrabar). On reaching the trigger the
                # stop jumps to breakeven, then ratchets to the prior CLOSED candle extreme; exit when
                # a candle CLOSES through the trail (SPOT_TRAIL_EXIT). Opposite-close / 15:20 still win.
                if not _trail_armed:
                    if (is_long and m_lo <= stop_spot) or (not is_long and m_hi >= stop_spot):
                        return {
                            "st_pnl_pts": -sl_pts,
                            "fx_pnl_pts": -sl_pts,
                            "exit_spot": stop_spot,
                            "exit_reason": "SPOT_SL_HIT",
                            "trail_steps": [f"SL {int(sl_pts)}", f"SL hit {stop_spot:.1f}"],
                            "mfe_pts": 0.0,
                            "entry_day": entry_day,
                            "entry_hm": entry_hm,
                            "exit_day": m_day,
                            "exit_hm": m_hm,
                            "exit_ts": m_ts,
                            "is_ambiguous": False,
                        }
                    if (is_long and m_hi >= trigger_spot) or (not is_long and m_lo <= trigger_spot):
                        _trail_armed = True
                        _trail_stop = entry_spot if trail_move_to_breakeven else stop_spot
                if _trail_armed:
                    # ratchet to the prior COMPLETED 15m candle extreme (monotonic)
                    if _prev15_ext is not None:
                        _trail_stop = (max(_trail_stop, _prev15_ext) if is_long
                                       else min(_trail_stop, _prev15_ext))
                    # exit the INSTANT price TOUCHES the stop intrabar (owner spec: touch, not close)
                    if (is_long and m_lo <= _trail_stop) or (not is_long and m_hi >= _trail_stop):
                        # Gap-aware fill: fill AT the stop when the bar traded through it; if the bar
                        # GAPPED past the stop (open already beyond it), the fill is the open — the
                        # first executable price — not the un-traded stop (ChatGPT review P1#4).
                        fill = min(_trail_stop, m_o) if is_long else max(_trail_stop, m_o)
                        _t = round(fill, 2)
                        pnl = round((_t - entry_spot) if is_long else (entry_spot - _t), 2)
                        return {
                            "st_pnl_pts": pnl,
                            "fx_pnl_pts": pnl,
                            "exit_spot": _t,
                            "exit_reason": "SPOT_TRAIL_EXIT",
                            "trail_steps": [f"SL {int(sl_pts)}", f"Trigger +{int(_trig_pts)}",
                                            f"Trail exit {_t:.1f}"],
                            "mfe_pts": max(0.0, pnl),
                            "entry_day": entry_day,
                            "entry_hm": entry_hm,
                            "exit_day": m_day,
                            "exit_hm": m_hm,
                            "exit_ts": m_ts,
                            "is_ambiguous": False,
                        }

            # 5. Check opposite 8 EMA close at 15m candle close ONLY
            for c_ts, b15 in b15_by_close_ts.items():
                if c_ts <= m_ts and c_ts not in checked_15m_closes and c_ts > threshold_ts:
                    checked_15m_closes.add(c_ts)
                    c15 = float(b15.get("close") or m_c)
                    e8_15 = float(b15.get("e8") or 0.0)
                    if e8_15 > 0 and exit_on_opposite_close:
                        opp_close = (c15 < e8_15) if is_long else (c15 > e8_15)
                        if opp_close:
                            pnl = round((c15 - entry_spot) if is_long else (entry_spot - c15), 2)
                            return {
                                "st_pnl_pts": pnl,
                                "fx_pnl_pts": pnl,
                                "exit_spot": c15,
                                "exit_reason": "OPPOSITE_8EMA_CLOSE",
                                "trail_steps": [f"SL {int(sl_pts)}", f"Opposite 8 EMA Close {c15:.1f}"],
                                "mfe_pts": max(0.0, pnl),
                                "entry_day": entry_day,
                                "entry_hm": entry_hm,
                                "exit_day": m_day,
                                "exit_hm": m_hm,
                                "exit_ts": m_ts,
                                "is_ambiguous": False,
                            }

        # If 1m walk completed without exit, square off at final bar
        last_c = float(candles.iloc[-1]["close"]) if not candles.empty else entry_spot
        last_day = str(candles.iloc[-1].get("day") or entry_day) if not candles.empty else entry_day
        last_hm = str(candles.iloc[-1].get("hm") or "15:20") if not candles.empty else "15:20"
        last_ts = int(candles.iloc[-1].get("ts") or 0) if not candles.empty else 0
        pnl = round((last_c - entry_spot) if is_long else (entry_spot - last_c), 2)
        return {
            "st_pnl_pts": pnl,
            "fx_pnl_pts": pnl,
            "exit_spot": last_c,
            "exit_reason": f"EOD_SQUARE_OFF_{eod_hm}",
            "trail_steps": [f"SL {int(sl_pts)}", f"EOD {last_c:.1f}"],
            "mfe_pts": max(0.0, pnl),
            "entry_day": entry_day,
            "entry_hm": entry_hm,
            "exit_day": last_day,
            "exit_hm": last_hm,
            "exit_ts": last_ts,
            "is_ambiguous": False,
        }

    # Fallback to 15m walk if day_1m is not provided
    for f_idx in range(start_idx, len(bars)):
        fb = bars[f_idx]
        fh = float(fb.get("high") or entry_spot)
        fl = float(fb.get("low") or entry_spot)
        fc = float(fb.get("close") or entry_spot)
        f_day = str(fb.get("day") or entry_day)
        f_hm = str(fb.get("hm") or entry_hm)
        f_ts = int(fb.get("ts") or 0)

        if f_hm >= eod_hm:
            pnl = round((fc - entry_spot) if is_long else (entry_spot - fc), 2)
            return {
                "st_pnl_pts": pnl,
                "fx_pnl_pts": pnl,
                "exit_spot": fc,
                "exit_reason": f"EOD_SQUARE_OFF_{eod_hm}",
                "trail_steps": [f"SL {int(sl_pts)}", f"EOD 15:20 {fc:.1f}"],
                "mfe_pts": max(0.0, pnl),
                "entry_day": entry_day,
                "entry_hm": entry_hm,
                "exit_day": f_day,
                "exit_hm": f_hm,
                "exit_ts": f_ts + 900,
                "is_ambiguous": False,
            }

        is_amb = False
        if is_long:
            if fh >= target_spot and fl <= stop_spot:
                is_amb = True
        else:
            if fl <= target_spot and fh >= stop_spot:
                is_amb = True

        if is_amb:
            return {
                "st_pnl_pts": -sl_pts,
                "fx_pnl_pts": -sl_pts,
                "exit_spot": stop_spot,
                "exit_reason": "AMBIGUOUS",
                "trail_steps": [f"SL {int(sl_pts)}", "AMBIGUOUS bar"],
                "mfe_pts": tgt_pts,
                "entry_day": entry_day,
                "entry_hm": entry_hm,
                "exit_day": f_day,
                "exit_hm": f_hm,
                "exit_ts": f_ts + 900,
                "is_ambiguous": True,
            }

        if (is_long and fl <= stop_spot) or (not is_long and fh >= stop_spot):
            return {
                "st_pnl_pts": -sl_pts,
                "fx_pnl_pts": -sl_pts,
                "exit_spot": stop_spot,
                "exit_reason": "SPOT_SL_HIT",
                "trail_steps": [f"SL {int(sl_pts)}", f"SL hit {stop_spot:.1f}"],
                "mfe_pts": 0.0,
                "entry_day": entry_day,
                "entry_hm": entry_hm,
                "exit_day": f_day,
                "exit_hm": f_hm,
                "exit_ts": f_ts + 900,
                "is_ambiguous": False,
            }

        if (is_long and fh >= target_spot) or (not is_long and fl <= target_spot):
            return {
                "st_pnl_pts": tgt_pts,
                "fx_pnl_pts": tgt_pts,
                "exit_spot": target_spot,
                "exit_reason": "SPOT_TARGET_HIT",
                "trail_steps": [f"SL {int(sl_pts)}", f"Target hit {target_spot:.1f}"],
                "mfe_pts": tgt_pts,
                "entry_day": entry_day,
                "entry_hm": entry_hm,
                "exit_day": f_day,
                "exit_hm": f_hm,
                "exit_ts": f_ts + 900,
                "is_ambiguous": False,
            }

        e8_here = float(fb.get("e8") or 0.0)
        if e8_here > 0 and exit_on_opposite_close:
            opp_close = (fc < e8_here) if is_long else (fc > e8_here)
            if opp_close:
                pnl = round((fc - entry_spot) if is_long else (entry_spot - fc), 2)
                bar_close_hm = (
                    pd.to_datetime(f_ts + 900, unit="s", utc=True)
                    .tz_convert("Asia/Kolkata")
                    .strftime("%H:%M")
                    if f_ts > 0
                    else f_hm
                )
                return {
                    "st_pnl_pts": pnl,
                    "fx_pnl_pts": pnl,
                    "exit_spot": fc,
                    "exit_reason": "OPPOSITE_8EMA_CLOSE",
                    "trail_steps": [f"SL {int(sl_pts)}", f"Opposite 8 EMA Close {fc:.1f}"],
                    "mfe_pts": max(0.0, pnl),
                    "entry_day": entry_day,
                    "entry_hm": entry_hm,
                    "exit_day": f_day,
                    "exit_hm": bar_close_hm,
                    "exit_ts": f_ts + 900,
                    "is_ambiguous": False,
                }

    last_b = bars[-1] if bars else {}
    fc = float(last_b.get("close") or entry_spot)
    pnl = round((fc - entry_spot) if is_long else (entry_spot - fc), 2)
    return {
        "st_pnl_pts": pnl,
        "fx_pnl_pts": pnl,
        "exit_spot": fc,
        "exit_reason": f"EOD_SQUARE_OFF_{eod_hm}",
        "trail_steps": [f"SL {int(sl_pts)}"],
        "mfe_pts": max(0.0, pnl),
        "entry_day": entry_day,
        "entry_hm": entry_hm,
        "exit_day": str(last_b.get("day") or entry_day),
        "exit_hm": str(last_b.get("hm") or "15:20"),
        "exit_ts": int(last_b.get("ts") or 0) + 900,
        "is_ambiguous": False,
    }


