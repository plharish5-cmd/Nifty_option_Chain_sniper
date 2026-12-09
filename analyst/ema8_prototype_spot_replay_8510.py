"""Spot-only 15m EMA8 prototype replay helpers (no backend/httpx import)."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from analyst.ema8_prototype_8510 import (
    DEFAULT_CFG,
    get_effective_touch_tolerance,
    live_spot_within_touch_tolerance,
    normalize_arm_mode,
)
from analyst.ema8_prototype_cfg_overlay_8510 import TRAILING_FIXED_40
from analyst.nse_spot_candles_8510 import ema4_ema8, epoch_seconds as _epoch_seconds, resample_nse_15m

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
MARKET_DB = ROOT / "ict_smc_app/backend/data/ict_smc.sqlite3"
WARMUP_DAYS = 28
CURRENT_BAR_HM = ""

EOD_HM = "15:20"
REPLAY_DAYS_DEFAULT = ("2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08")


@dataclass
class ReplayConfig:
    name: str
    arm_mode: str = "any_close"
    touch_tol_pts: float = 3.0
    target_pts: float = 40.0
    sl_pts: float = 40.0
    square_off_time: str = EOD_HM
    trailing_mode: str = TRAILING_FIXED_40
    trail_after_target_enabled: bool = False
    cutoff_enabled: bool = False
    cutoff_hhmm: str = ""
    chop_box_cooldown_enabled: bool = False
    chop_box_range_pts: float = 15.0
    be_lock_trigger_pts: float = 0.0
    be_lock_offset_pts: float = 3.0

    def to_proto_block(self) -> Dict[str, Any]:
        block = dict(DEFAULT_CFG)
        block.update(
            {
                "enabled": True,
                "arm_mode": normalize_arm_mode({"arm_mode": self.arm_mode}),
                "touch_tol_pts": float(self.touch_tol_pts),
                "target_pts": float(self.target_pts),
                "sl_pts": float(self.sl_pts),
                "square_off_time": str(self.square_off_time),
                "trailing_mode": self.trailing_mode,
                "trail_after_target_enabled": bool(self.trail_after_target_enabled),
                "trail_trigger_pts": float(self.target_pts),
                "trail_move_to_breakeven": True,
                "reentry_after_stop_loss": True,
                "reentry_same_side": True,
                "retouch_requires_away": False,
                "slow_market_exact_line": False,
                "ribbon_filter_enabled": False,
                "ema_separation_enabled": False,
                "supertrend_enabled": False,
                "oi_direction_filter_enabled": False,
                "backtest_tick_seconds": 30.0,
            }
        )
        oi = dict(block.get("oi_filters") or {})
        oi["mode"] = "log_only"
        oi["switches"] = {k: False for k in (oi.get("switches") or {})}
        block["oi_filters"] = oi
        block.update(
            {
                "cutoff_enabled": bool(self.cutoff_enabled),
                "cutoff_hhmm": str(self.cutoff_hhmm)[:5],
                "chop_box_cooldown_enabled": bool(self.chop_box_cooldown_enabled),
                "chop_box_range_pts": float(self.chop_box_range_pts),
                "be_lock_trigger_pts": float(self.be_lock_trigger_pts),
                "be_lock_offset_pts": float(self.be_lock_offset_pts),
            }
        )
        return block


CONFIG_A = ReplayConfig(
    name="Fixed 40/40",
    trailing_mode=TRAILING_FIXED_40,
    trail_after_target_enabled=False,
)
CONFIG_B = ReplayConfig(
    name="8 EMA / Candle Trail",
    trailing_mode="candle_trail",
    trail_after_target_enabled=True,
)
CONFIG_BASELINE = ReplayConfig(
    name="Baseline",
    cutoff_enabled=False,
    chop_box_cooldown_enabled=False,
    be_lock_trigger_pts=0.0,
)
CONFIG_IMPROVED = ReplayConfig(
    name="Default Improved",
    cutoff_enabled=True,
    chop_box_cooldown_enabled=True,
    be_lock_trigger_pts=0.0,
)


def scoreboard(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not trades:
        return {
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": 0.0,
            "total_spot_pts": 0.0,
            "avg_spot_pts": 0.0,
            "best_trade": 0.0,
            "worst_trade": 0.0,
            "max_drawdown_pts": 0.0,
        }
    pts = [float(t["spot_pts"]) for t in trades]
    wins = sum(1 for p in pts if p > 0)
    losses = sum(1 for p in pts if p < 0)
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pts:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    n = len(pts)
    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(100.0 * wins / n, 1),
        "total_spot_pts": round(sum(pts), 2),
        "avg_spot_pts": round(sum(pts) / n, 2),
        "best_trade": round(max(pts), 2),
        "worst_trade": round(min(pts), 2),
        "max_drawdown_pts": round(max_dd, 2),
    }


def format_ts_ist(ts: Optional[int]) -> str:
    if ts is None or int(ts) <= 0:
        return "?"
    return (
        pd.to_datetime(int(ts), unit="s", utc=True)
        .tz_convert(IST)
        .strftime("%Y-%m-%d %H:%M:%S IST")
    )


def rth_bar_counts_in_range(
    market_db: Path,
    from_day: str,
    to_day: str,
    sec_id: str = "13",
) -> Dict[str, int]:
    """Per-session RTH 1m bar counts between inclusive ISO dates."""
    if not market_db.exists():
        return {}
    with sqlite3.connect(f"file:{market_db}?mode=ro", uri=True, timeout=30) as conn:
        rows = conn.execute(
            """
            SELECT date(ts, 'unixepoch', '+330 minutes') AS d, COUNT(*) AS n
            FROM candles_1m
            WHERE sec_id=?
              AND date(ts, 'unixepoch', '+330 minutes') BETWEEN ? AND ?
              AND strftime('%H:%M', ts, 'unixepoch', '+330 minutes') BETWEEN '09:15' AND '15:30'
            GROUP BY d
            ORDER BY d
            """,
            (sec_id, from_day, to_day),
        ).fetchall()
    return {str(d): int(n) for d, n in rows}


def session_ohlc_from_sqlite(market_db: Path, session_day: str, sec_id: str = "13") -> Dict[str, Any]:
    """Session 09:15–15:30 OHLC summary for NIFTY spot 1m (sec_id=13)."""
    if not market_db.exists():
        raise FileNotFoundError(f"market db missing: {market_db}")
    with sqlite3.connect(f"file:{market_db}?mode=ro", uri=True, timeout=10) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*), MIN(ts), MAX(ts),
                   (SELECT o FROM candles_1m WHERE sec_id=? AND date(ts,'unixepoch','+330 minutes')=?
                    AND strftime('%H:%M', ts, 'unixepoch', '+330 minutes') BETWEEN '09:15' AND '15:30'
                    ORDER BY ts ASC LIMIT 1),
                   (SELECT MAX(h) FROM candles_1m WHERE sec_id=? AND date(ts,'unixepoch','+330 minutes')=?
                    AND strftime('%H:%M', ts, 'unixepoch', '+330 minutes') BETWEEN '09:15' AND '15:30'),
                   (SELECT MIN(l) FROM candles_1m WHERE sec_id=? AND date(ts,'unixepoch','+330 minutes')=?
                    AND strftime('%H:%M', ts, 'unixepoch', '+330 minutes') BETWEEN '09:15' AND '15:30'),
                   (SELECT c FROM candles_1m WHERE sec_id=? AND date(ts,'unixepoch','+330 minutes')=?
                    AND strftime('%H:%M', ts, 'unixepoch', '+330 minutes') BETWEEN '09:15' AND '15:30'
                    ORDER BY ts DESC LIMIT 1)
            FROM candles_1m
            WHERE sec_id=? AND date(ts,'unixepoch','+330 minutes')=?
              AND strftime('%H:%M', ts, 'unixepoch', '+330 minutes') BETWEEN '09:15' AND '15:30'
            """,
            (sec_id, session_day, sec_id, session_day, sec_id, session_day, sec_id, session_day, sec_id, session_day),
        ).fetchone()
    return {
        "session_day": session_day,
        "sec_id": sec_id,
        "bar_count": int(row[0] or 0),
        "ts_first": int(row[1] or 0),
        "ts_last": int(row[2] or 0),
        "open": float(row[3]) if row[3] is not None else None,
        "high": float(row[4]) if row[4] is not None else None,
        "low": float(row[5]) if row[5] is not None else None,
        "close": float(row[6]) if row[6] is not None else None,
    }


def session_ohlc_from_dhan_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"bar_count": 0, "open": None, "high": None, "low": None, "close": None, "ts_first": 0, "ts_last": 0}
    ordered = sorted(rows, key=lambda r: int(r["ts"]))
    highs = [float(r["h"]) for r in ordered]
    lows = [float(r["l"]) for r in ordered]
    return {
        "bar_count": len(ordered),
        "ts_first": int(ordered[0]["ts"]),
        "ts_last": int(ordered[-1]["ts"]),
        "open": float(ordered[0]["o"]),
        "high": max(highs),
        "low": min(lows),
        "close": float(ordered[-1]["c"]),
    }


def compare_ohlc(local: Dict[str, Any], remote: Dict[str, Any]) -> Dict[str, Any]:
    def delta(a: Optional[float], b: Optional[float]) -> Optional[float]:
        if a is None or b is None:
            return None
        return round(float(b) - float(a), 4)

    return {
        "bars_local": local.get("bar_count"),
        "bars_dhan": remote.get("bar_count"),
        "d_open": delta(local.get("open"), remote.get("open")),
        "d_high": delta(local.get("high"), remote.get("high")),
        "d_low": delta(local.get("low"), remote.get("low")),
        "d_close": delta(local.get("close"), remote.get("close")),
    }


def is_candle_trail_mode(proto_block: Dict[str, Any]) -> bool:
    tm = str(proto_block.get("trailing_mode") or "").lower().replace("-", "_")
    return tm in ("candle_trail", "ema_candle_trail")


def load_spot_frames(
    market_db: Path, session_day: str, warmup_days: int = WARMUP_DAYS
) -> Tuple[pd.DataFrame, pd.DataFrame, List[Dict[str, Any]], Dict[str, pd.DataFrame]]:
    warmup_from = (date.fromisoformat(session_day) - timedelta(days=warmup_days)).isoformat()
    to_date = session_day
    if not market_db.exists():
        raise FileNotFoundError(f"market db missing: {market_db}")

    with sqlite3.connect(f"file:{market_db}?mode=ro", uri=True, timeout=10) as conn:
        q = """
            SELECT ts, o AS open, h AS high, l AS low, c AS close, v AS volume,
                   date(ts, 'unixepoch', '+330 minutes') AS day,
                   strftime('%H:%M', ts, 'unixepoch', '+330 minutes') AS hm
            FROM candles_1m
            WHERE sec_id = '13'
              AND date(ts, 'unixepoch', '+330 minutes') >= ?
              AND date(ts, 'unixepoch', '+330 minutes') <= ?
            ORDER BY ts ASC
        """
        df_all = pd.read_sql_query(q, conn, params=(warmup_from, to_date))

    if df_all.empty:
        raise RuntimeError(f"No 1m candles for {session_day}")

    df_all = df_all[(df_all["hm"] >= "09:15") & (df_all["hm"] <= "15:30")].copy()
    df_all["dt"] = pd.to_datetime(df_all["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df_15m = resample_nse_15m(df_all.set_index("dt")).reset_index()
    dt_col = "datetime" if "datetime" in df_15m.columns else df_15m.columns[0]
    df_15m["ts"] = _epoch_seconds(df_15m[dt_col])
    df_15m["day"] = pd.to_datetime(df_15m[dt_col]).dt.strftime("%Y-%m-%d")
    df_15m["hm"] = pd.to_datetime(df_15m[dt_col]).dt.strftime("%H:%M")
    df_15m["e4"], df_15m["e8"] = ema4_ema8(df_15m["close"])
    bars = df_15m.to_dict(orient="records")
    day_to_1m = {str(d): g for d, g in df_all.groupby("day")}
    return df_all, df_15m, bars, day_to_1m


def exit_reason_label(reason: str) -> str:
    r = str(reason or "").upper()
    if "TRAIL" in r or "TSL" in r or "GREEN_LOW" in r or "RED_HIGH" in r:
        return "TSL"
    if "TARGET" in r or "40PT" in r:
        return "TARGET"
    if "SL_HIT" in r or r == "SPOT_SL_HIT" or "AMBIGUOUS" in r:
        return "SL"
    if "OPPOSITE" in r:
        return "OPPOSITE_CLOSE"
    if "EOD" in r:
        return "EOD"
    return r or "?"


def _wick_touch_without_spot(
    *,
    bullish: bool,
    e8_val: float,
    tol: float,
    tick_high: float,
    tick_low: float,
    candle_high: float,
    candle_low: float,
    retouch_requires_away: bool,
    arm: Dict[str, Any],
    away_pts: float,
) -> bool:
    if retouch_requires_away:
        if bullish:
            if not arm.get("away_seen"):
                return False
            return tick_low <= e8_val + tol
        if not arm.get("away_seen"):
            return False
        return tick_high >= e8_val - tol
    lo = min(candle_low, tick_low)
    hi = max(candle_high, tick_high)
    if bullish:
        return lo <= e8_val + tol
    return hi >= e8_val - tol


@contextmanager
def instrument_retouch(
    events: List[Dict[str, Any]], session_day: str, cfg: Dict[str, Any]
) -> Generator[None, None, None]:
    import analyst.ema8_prototype_8510 as ep

    orig = ep.check_retouch
    tol_default = get_effective_touch_tolerance(cfg)
    away_default = float(cfg.get("away_min_pts", tol_default))

    def wrapped(arm, **kw):
        out = orig(arm, **kw)
        if out:
            return out
        tol = float(kw.get("tol") if kw.get("tol") is not None else tol_default)
        spot = float(kw.get("spot") or 0)
        e8 = float(kw.get("e8_val") or 0)
        if spot <= 0 or e8 <= 0:
            return out
        retouch_requires_away = bool(
            kw.get("retouch_requires_away", cfg.get("retouch_requires_away", True))
        )
        away_pts = float(kw.get("away_pts") if kw.get("away_pts") is not None else away_default)
        bullish = bool(kw.get("bullish"))
        tick_h = float(kw.get("tick_high") if kw.get("tick_high") is not None else spot)
        tick_l = float(kw.get("tick_low") if kw.get("tick_low") is not None else spot)
        ch = float(kw.get("candle_high") if kw.get("candle_high") is not None else tick_h)
        cl = float(kw.get("candle_low") if kw.get("candle_low") is not None else tick_l)
        wick = _wick_touch_without_spot(
            bullish=bullish,
            e8_val=e8,
            tol=tol,
            tick_high=tick_h,
            tick_low=tick_l,
            candle_high=ch,
            candle_low=cl,
            retouch_requires_away=retouch_requires_away,
            arm=arm,
            away_pts=away_pts,
        )
        if wick and not live_spot_within_touch_tolerance(spot, e8, tol):
            ts = int(kw.get("tick_ts") or 0)
            hm = CURRENT_BAR_HM or (
                pd.to_datetime(ts, unit="s", utc=True).tz_convert(IST).strftime("%H:%M:%S")
                if ts > 0
                else ""
            )
            events.append(
                {
                    "type": "CHASE BLOCKED",
                    "day": session_day,
                    "time": hm,
                    "direction": "LONG" if bullish else "SHORT",
                    "dynamic_8ema": round(e8, 2),
                    "spot": round(spot, 2),
                    "dist_pts": round(abs(spot - e8), 2),
                    "rule": "live_spot_within_touch_tolerance — wick in band but spot > ±tol from 8 EMA",
                }
            )
        return out

    ep.check_retouch = wrapped
    try:
        yield
    finally:
        ep.check_retouch = orig


def simulate_prototype_15m_candle_trail_spot_exit(
    bars: List[Dict[str, Any]],
    start_idx: int,
    entry_spot: float,
    is_long: bool,
    sl_pts: float,
    eod_hm: str,
    *,
    day_1m: Optional[pd.DataFrame] = None,
    entry_ts: Optional[int] = None,
    exit_on_opposite_close: bool = True,
) -> Dict[str, Any]:
    """15m green-low / red-high candle trail (spot-only, matches proto15m_exit_tick)."""
    from analyst.ema8_prototype_15m_exit_8510 import LOCK_PTS, proto15m_exit_tick

    entry_day = str(bars[start_idx].get("day") or "") if 0 <= start_idx < len(bars) else ""
    entry_hm = str(bars[start_idx].get("hm") or "") if 0 <= start_idx < len(bars) else ""
    stop_spot = round(entry_spot - sl_pts, 2) if is_long else round(entry_spot + sl_pts, 2)

    b15_by_close_ts: Dict[int, Dict[str, Any]] = {}
    for b in bars:
        b_ts = int(b.get("ts") or 0)
        if b_ts > 0:
            b15_by_close_ts[b_ts + 900] = b

    profit_40_locked = False
    spot_40 = False
    opt_40 = False
    spot_mfe = 0.0
    opt_mfe = 0.0
    highest_ltp = entry_spot
    tsl_spot: Optional[float] = None
    tsl_source = ""
    checked_15m: set[int] = set()

    def _result(exit_spot: float, reason: str, m_ts: int, m_day: str, m_hm: str) -> Dict[str, Any]:
        pnl = round((exit_spot - entry_spot) if is_long else (entry_spot - exit_spot), 2)
        return {
            "st_pnl_pts": pnl,
            "fx_pnl_pts": pnl,
            "exit_spot": round(exit_spot, 2),
            "exit_reason": reason,
            "trail_steps": [f"SL {int(sl_pts)}", reason],
            "mfe_pts": max(0.0, spot_mfe),
            "entry_day": entry_day,
            "entry_hm": entry_hm,
            "exit_day": m_day,
            "exit_hm": m_hm,
            "exit_ts": m_ts,
            "is_ambiguous": False,
        }

    if day_1m is None or day_1m.empty:
        return simulate_prototype_spot_exit_fallback_15m(
            bars, start_idx, entry_spot, is_long, sl_pts, LOCK_PTS, eod_hm, exit_on_opposite_close
        )

    threshold_ts = int(entry_ts) if (entry_ts is not None and entry_ts > 0) else int(bars[start_idx].get("ts") or 0)
    candles = day_1m[day_1m["ts"] > threshold_ts].sort_values("ts")
    _cur15_key: Optional[int] = None
    _o = _h = _l = _c = 0.0
    _cur15_ts = 0

    for _, row in candles.iterrows():
        m_ts = int(row["ts"])
        m_hi = float(row["high"])
        m_lo = float(row["low"])
        m_c = float(row["close"])
        m_o = float(row.get("open") or m_c)
        m_day = str(row.get("day") or entry_day)
        m_hm = str(row.get("hm") or "")
        if not m_hm and m_ts > 0:
            m_hm = pd.to_datetime(m_ts, unit="s", utc=True).tz_convert("Asia/Kolkata").strftime("%H:%M")

        if m_hm >= eod_hm:
            return _result(m_c, f"EOD_SQUARE_OFF_{eod_hm}", m_ts, m_day, m_hm)

        bucket = (m_ts // 900) * 900
        apply_bar = False
        bar_15m: Optional[Dict[str, Any]] = None
        if _cur15_key is None:
            _cur15_key = bucket
            _o, _h, _l, _c = m_o, m_hi, m_lo, m_c
            _cur15_ts = m_ts
        elif bucket != _cur15_key:
            bar_15m = {"open": _o, "high": _h, "low": _l, "close": _c, "ts": _cur15_ts}
            apply_bar = True
            _cur15_key = bucket
            _o, _h, _l, _c = m_o, m_hi, m_lo, m_c
            _cur15_ts = m_ts
        else:
            _h = max(_h, m_hi)
            _l = min(_l, m_lo)
            _c = m_c

        if not profit_40_locked:
            if (is_long and m_lo <= stop_spot) or (not is_long and m_hi >= stop_spot):
                return _result(stop_spot, "SPOT_SL_HIT", m_ts, m_day, m_hm)

        ltp_proxy = entry_spot + (m_c - entry_spot)
        tick = proto15m_exit_tick(
            is_long=is_long,
            entry=entry_spot,
            ltp=ltp_proxy,
            spot_entry=entry_spot,
            spot_idx=m_c,
            profit_40_locked=profit_40_locked,
            spot_40_reached=spot_40,
            option_40_reached=opt_40,
            spot_mfe_pts=spot_mfe,
            option_mfe_pts=opt_mfe,
            highest_ltp=highest_ltp,
            tsl_spot=tsl_spot,
            tsl_source=tsl_source,
            bar=bar_15m,
            apply_bar=apply_bar,
            enable_candle_trail=True,
        )
        profit_40_locked = tick.profit_40_locked
        spot_40 = tick.spot_40_reached
        opt_40 = tick.option_40_reached
        spot_mfe = tick.spot_mfe_pts
        opt_mfe = tick.option_mfe_pts
        highest_ltp = tick.highest_ltp
        tsl_spot = tick.tsl_spot
        tsl_source = tick.tsl_source

        if tick.should_close:
            return _result(m_c, tick.exit_reason, m_ts, m_day, m_hm)

        if tsl_spot is not None:
            if (is_long and m_lo <= float(tsl_spot)) or (not is_long and m_hi >= float(tsl_spot)):
                fill = min(float(tsl_spot), m_o) if is_long else max(float(tsl_spot), m_o)
                return _result(fill, tick.tsl_source + "_TSL_HIT", m_ts, m_day, m_hm)

        for c_ts, b15 in b15_by_close_ts.items():
            if c_ts <= m_ts and c_ts not in checked_15m and c_ts > threshold_ts:
                checked_15m.add(c_ts)
                c15 = float(b15.get("close") or m_c)
                e8_15 = float(b15.get("e8") or 0.0)
                if e8_15 > 0 and exit_on_opposite_close:
                    opp = (c15 < e8_15) if is_long else (c15 > e8_15)
                    if opp:
                        return _result(c15, "OPPOSITE_8EMA_CLOSE", m_ts, m_day, m_hm)

    last = candles.iloc[-1] if not candles.empty else None
    if last is not None:
        m_c = float(last["close"])
        m_hm = str(last.get("hm") or "15:20")
        m_day = str(last.get("day") or entry_day)
        m_ts = int(last["ts"])
        return _result(m_c, f"EOD_SQUARE_OFF_{eod_hm}", m_ts, m_day, m_hm)
    return _result(entry_spot, f"EOD_SQUARE_OFF_{eod_hm}", threshold_ts, entry_day, eod_hm)


def simulate_prototype_spot_exit_fallback_15m(
    bars: List[Dict[str, Any]],
    start_idx: int,
    entry_spot: float,
    is_long: bool,
    sl_pts: float,
    tgt_pts: float,
    eod_hm: str,
    exit_on_opposite_close: bool,
) -> Dict[str, Any]:
    from analyst.prototype_spot_exit_sim_8510 import simulate_prototype_spot_exit

    return simulate_prototype_spot_exit(
        bars=bars,
        start_idx=start_idx,
        entry_spot=entry_spot,
        is_long=is_long,
        sl_pts=sl_pts,
        tgt_pts=tgt_pts,
        eod_hm=eod_hm,
        day_1m=None,
        exit_on_opposite_close=exit_on_opposite_close,
        trail_after_target=False,
    )


def simulate_spot_exit_for_proto(
    proto_block: Dict[str, Any],
    bars: List[Dict[str, Any]],
    start_idx: int,
    entry_spot: float,
    is_long: bool,
    sl_pts: float,
    tgt_pts: float,
    eod_hm: str,
    day_1m: Optional[pd.DataFrame],
    entry_ts: Optional[int],
) -> Dict[str, Any]:
    from analyst.prototype_spot_exit_sim_8510 import simulate_prototype_spot_exit

    if is_candle_trail_mode(proto_block):
        return simulate_prototype_15m_candle_trail_spot_exit(
            bars=bars,
            start_idx=start_idx,
            entry_spot=entry_spot,
            is_long=is_long,
            sl_pts=sl_pts,
            eod_hm=eod_hm,
            day_1m=day_1m,
            entry_ts=entry_ts,
            exit_on_opposite_close=True,
        )
    trail_on = bool(proto_block.get("trail_after_target_enabled", False))
    trail_trig = float(proto_block.get("trail_trigger_pts") or tgt_pts)
    trail_be = bool(proto_block.get("trail_move_to_breakeven", True))
    return simulate_prototype_spot_exit(
        bars=bars,
        start_idx=start_idx,
        entry_spot=entry_spot,
        is_long=is_long,
        sl_pts=sl_pts,
        tgt_pts=tgt_pts,
        eod_hm=eod_hm,
        day_1m=day_1m,
        entry_ts=entry_ts,
        exit_on_opposite_close=True,
        trail_after_target=trail_on,
        trail_trigger_pts=trail_trig,
        trail_move_to_breakeven=trail_be,
        be_lock_trigger_pts=float(proto_block.get("be_lock_trigger_pts") or 0.0),
        be_lock_offset_pts=float(proto_block.get("be_lock_offset_pts") or 3.0),
    )