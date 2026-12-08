#!/usr/bin/env python3
"""Full-day EMA8 Prototype spot replay (read-only) for marked validation dates.

Uses stored NSE Nifty spot 1m (sec_id=13), the real backtest evaluator path, and
Wednesday live Prototype settings in a private config (never writes terminal8510_config.json).

.venv/bin/python scripts/replay_ema8_prototype_8510.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyst.ema8_prototype_8510 import (  # noqa: E402
    DEFAULT_CFG,
    append_cross_arm_actions,
    bar_close_arm_triggers,
    backtest_ema8_prototype_at_bar,
    get_effective_touch_tolerance,
    live_spot_within_touch_tolerance,
    load_ema8_prototype_cfg,
    note_prototype_exit,
    reentry_enabled,
)
from analyst.nse_spot_candles_8510 import ema4_ema8, epoch_seconds as _epoch_seconds, resample_nse_15m
from analyst.prior_session_position_reconcile_8510 import reconcile_prior_session_paper_positions
from analyst.terminal8510_backend import QuantTerminalBackend, _proto_trail_cfg, simulate_prototype_spot_exit

IST = ZoneInfo("Asia/Kolkata")
REPLAY_DAYS = ("2026-11-23", "2026-11-06")
MARKET_DB = ROOT / "ict_smc_app/backend/data/ict_smc.sqlite3"
WARMUP_DAYS = 28

OWNER_EXPECTED: Dict[str, List[Dict[str, Any]]] = {
    "2026-11-23": [
        {"hm": "09:30", "side": "PE", "note": "~25733 entry; +40 then TSL ~25602 @10:15"},
        {"hm": "11:15", "side": "PE", "note": "SL on wick"},
        {"hm": "11:30", "side": "PE", "note": "re-arm 11:15 close; trail to ~13:45"},
        {"hm": "14:00", "side": "PE", "note": "+40 target"},
        {"hm": "14:30", "side": "PE", "note": "+40 / trail"},
    ],
    "2026-11-06": [
        {"hm": "09:15", "side": "PE", "note": "Short; SL ~09:30 then CE armed"},
        {"hm": "10:45", "side": "CE", "note": "+40 target ~12:00"},
        {"hm": "13:00", "side": "CE", "note": "+40 target ~13:30"},
    ],
}


def wednesday_proto_block(*, arm_mode: str = "cross_only") -> Dict[str, Any]:
    """Wednesday live desk Prototype knobs (exact owner replay spec)."""
    from analyst.ema8_prototype_8510 import normalize_arm_mode

    block = dict(DEFAULT_CFG)
    block.update(
        {
            "enabled": True,
            "arm_mode": normalize_arm_mode({"arm_mode": arm_mode}),
            "reentry_after_stop_loss": True,
            "reentry_same_side": True,
            "touch_tol_pts": 3.0,
            "slow_market_exact_line": False,
            "arm_until_opposite_close": True,
            "retouch_requires_away": False,
            "target_pts": 40.0,
            "sl_pts": 40.0,
            "trail_after_target_enabled": True,
            "trail_trigger_pts": 40.0,
            "trail_move_to_breakeven": True,
            "square_off_time": "15:15",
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
    return block


def private_scanner_cfg(tmp: Path) -> Dict[str, Any]:
    cfg_path = ROOT / "analyst/terminal8510_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    market = Path(str(cfg.get("market_db_path") or str(MARKET_DB)))
    cfg["market_db_path"] = str(market if market.is_absolute() else (ROOT / market))
    cfg["ledger_db_path"] = str(tmp / "ledger.sqlite3")
    scanner = cfg.setdefault("scanner", {})
    scanner["ema8_prototype"] = wednesday_proto_block()
    private = tmp / "config.json"
    private.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        os.chmod(private, 0o600)
    except OSError:
        pass
    backend = QuantTerminalBackend(str(private))
    reconcile_prior_session_paper_positions(backend, today=datetime.now(IST).strftime("%Y-%m-%d"))
    return cfg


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


def _hm_full(day: str, hm: str) -> str:
    return f"{day} {hm[:5] if len(hm) >= 5 else hm}"


def _exit_reason_label(reason: str) -> str:
    r = str(reason or "").upper()
    if "TRAIL" in r:
        return "TSL"
    if "TARGET" in r:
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
    """True when bar/tick range touched EMA band but live spot might fail chase guard."""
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


_CURRENT_BAR_HM: str = ""


@contextmanager
def instrument_retouch(events: List[Dict[str, Any]], session_day: str, cfg: Dict[str, Any]):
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
            hm = _CURRENT_BAR_HM or (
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


def replay_session(
    session_day: str,
    bars: List[Dict[str, Any]],
    df_15m: pd.DataFrame,
    day_to_1m: Dict[str, pd.DataFrame],
    scanner_cfg: Dict[str, Any],
    market_db: Path,
    proto_block_override: Optional[Dict[str, Any]] = None,
    session_start_hm: str = "09:15",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    proto_block = proto_block_override or wednesday_proto_block()
    scanner_cfg = dict(scanner_cfg)
    scanner_cfg["ema8_prototype"] = proto_block
    cfg = load_ema8_prototype_cfg(scanner_cfg)
    eod_hm = str(proto_block.get("square_off_time") or "15:15")[:5]
    trail_on, trail_trig, trail_be = _proto_trail_cfg()

    events: List[Dict[str, Any]] = []
    trades: List[Dict[str, Any]] = []
    proto_state: Dict[str, Any] = {"day": session_day}

    global _CURRENT_BAR_HM
    with instrument_retouch(events, session_day, cfg):
        for idx in range(20, len(bars) - 1):
            b = bars[idx]
            if str(b.get("day") or "") != session_day:
                continue
            hm = str(b.get("hm") or "")
            if hm < "09:15" or hm >= "15:30":
                continue
            if hm < str(session_start_hm or "09:15")[:5]:
                continue
            _CURRENT_BAR_HM = hm

            bar_open_ts = int(b.get("ts") or 0)
            if proto_state.get("bt_open"):
                open_exit_ts = int(proto_state["bt_open"].get("exit_ts") or 0)
                if bar_open_ts >= open_exit_ts:
                    proto_state.pop("bt_open", None)

            signals = backtest_ema8_prototype_at_bar(
                bars,
                idx,
                proto_state,
                scanner_cfg,
                bb_gate_active=False,
                b15_df=df_15m,
                day_1m=day_to_1m.get(session_day),
                market_db=str(market_db),
            )

            b_prev = bars[idx - 1]
            c = float(b["close"])
            e8 = float(b["e8"])
            prev_c = float(b_prev["close"])
            prev_e8 = float(b_prev["e8"])
            o_bar = float(b.get("open") or c)
            bull_cross, bear_cross = bar_close_arm_triggers(
                cfg, prev_c=prev_c, prev_e8=prev_e8, c=c, e8=e8, open_p=o_bar
            )
            if bull_cross or bear_cross:
                cross_actions: List[Dict[str, Any]] = []
                append_cross_arm_actions(
                    cross_actions,
                    cfg=cfg,
                    proto_state=proto_state,
                    bull_cross=bull_cross,
                    bear_cross=bear_cross,
                    cross_open_ts=bar_open_ts,
                    e8_val=e8,
                    spot=c,
                )
                for act in cross_actions:
                    act["day"] = session_day
                    act["time"] = hm
                    events.append(act)

            for sid, sname, direc, tgt_pts, sl_pts, meta in signals:
                is_long = direc == "LONG"
                entry_spot = round(float(meta.get("entry_spot") or c), 2)
                entry_ts = int(meta.get("entry_ts") or bar_open_ts)
                e8_entry = round(float(meta.get("dynamic_e8_at_entry") or meta.get("e8") or e8), 2)
                entry_hm = str(meta.get("entry_hm") or hm)[:8]
                dist = round(entry_spot - e8_entry, 2)
                events.append(
                    {
                        "type": "RETOUCH_SEEN",
                        "day": session_day,
                        "time": entry_hm,
                        "direction": direc,
                        "dynamic_8ema": e8_entry,
                        "spot": entry_spot,
                    }
                )

                proto_res = simulate_prototype_spot_exit(
                    bars=bars,
                    start_idx=idx,
                    entry_spot=entry_spot,
                    is_long=is_long,
                    sl_pts=float(sl_pts),
                    tgt_pts=float(tgt_pts),
                    eod_hm=eod_hm,
                    day_1m=day_to_1m.get(session_day),
                    entry_ts=entry_ts,
                    exit_on_opposite_close=True,
                    trail_after_target=bool(trail_on),
                    trail_trigger_pts=trail_trig,
                    trail_move_to_breakeven=trail_be,
                )
                exit_spot = float(proto_res["exit_spot"])
                pnl = float(proto_res["st_pnl_pts"])
                ex_hm = str(proto_res.get("exit_hm") or "")[:8]
                ex_day = str(proto_res.get("exit_day") or session_day)
                reason = _exit_reason_label(str(proto_res.get("exit_reason") or ""))

                trades.append(
                    {
                        "entry_day": session_day,
                        "entry_hm": entry_hm,
                        "side": "CE" if is_long else "PE",
                        "direction": direc,
                        "entry_spot": entry_spot,
                        "e8": e8_entry,
                        "dist_from_e8": dist,
                        "exit_day": ex_day,
                        "exit_hm": ex_hm,
                        "exit_spot": round(exit_spot, 2),
                        "exit_reason": reason,
                        "raw_exit_reason": proto_res.get("exit_reason"),
                        "pnl_pts": round(pnl, 2),
                        "ambiguous": bool(proto_res.get("is_ambiguous")),
                    }
                )

                proto_state["bt_open"] = {
                    "direction": direc,
                    "entry_ts": entry_ts,
                    "exit_ts": int(proto_res.get("exit_ts") or 0),
                }
                note_prototype_exit(proto_state, cfg, direc, proto_res.get("exit_reason"))
                if not reentry_enabled(cfg):
                    proto_state["last_traded_direction"] = direc

    events.sort(key=lambda e: (e.get("day") or "", e.get("time") or "", e.get("type") or ""))
    trades.sort(key=lambda t: (t.get("entry_hm") or ""))
    return trades, events


def print_trade_table(day: str, trades: List[Dict[str, Any]]) -> None:
    print()
    print(f"=== {day} — Simulated Trade Table ===")
    hdr = (
        f"{'#':>3} | {'Entry Time':^10} | {'Side':^4} | {'Entry Spot':>10} | "
        f"{'8 EMA':>8} | {'Dist':>6} | {'Exit Time':^10} | {'Exit Spot':>10} | "
        f"{'Exit Reason':^16} | {'PnL':>8}"
    )
    print(hdr)
    print("-" * len(hdr))
    for i, t in enumerate(trades, 1):
        print(
            f"{i:3d} | {t['entry_hm'][:8]:^10} | {t['side']:^4} | {t['entry_spot']:10.2f} | "
            f"{t['e8']:8.2f} | {t['dist_from_e8']:+6.1f} | {t['exit_hm'][:8]:^10} | "
            f"{t['exit_spot']:10.2f} | {t['exit_reason']:^16} | {t['pnl_pts']:+8.1f}"
        )


def _dedupe_events(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out: List[Dict[str, Any]] = []
    for e in rows:
        key = (
            str(e.get("type")),
            str(e.get("time") or "")[:8],
            str(e.get("direction")),
            round(float(e.get("spot") or 0), 2),
            round(float(e.get("dynamic_8ema") or 0), 2),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def print_event_audit(day: str, events: List[Dict[str, Any]]) -> None:
    keep = {"ARM", "ARM_BLOCKED", "RETOUCH_SEEN", "CHASE BLOCKED"}
    rows = _dedupe_events([e for e in events if str(e.get("type")).upper() in {x.upper() for x in keep}])
    print()
    print(f"=== {day} — Event Audit (ARM / ARM_BLOCKED / RETOUCH / CHASE) ===")
    print(f"{'Time':^10} | {'Type':^14} | {'Dir':^6} | {'Spot':>10} | {'8 EMA':>10} | Detail")
    print("-" * 80)
    for e in rows:
        t = str(e.get("time") or "")[:8]
        typ = str(e.get("type") or "")
        d = str(e.get("direction") or "")[:6]
        spot = e.get("spot")
        e8 = e.get("dynamic_8ema")
        detail = str(e.get("reason") or e.get("rule") or e.get("dist_pts") or "")
        if e.get("dist_pts") is not None and "rule" in e:
            detail = f"dist {e['dist_pts']} pts | {e['rule']}"
        print(
            f"{t:^10} | {typ:^14} | {d:^6} | "
            f"{spot if spot is None else f'{float(spot):10.2f}'} | "
            f"{e8 if e8 is None else f'{float(e8):10.2f}'} | {detail}"
        )


def _parse_hm(hm: str) -> int:
    parts = hm.replace(":", " ").split()
    hh, mm = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    return hh * 60 + mm


def match_owner_diff(day: str, trades: List[Dict[str, Any]]) -> None:
    expected = OWNER_EXPECTED.get(day) or []
    print()
    print(f"=== {day} — Diff vs owner marked trades ===")
    used = set()
    for exp in expected:
        exp_min = _parse_hm(exp["hm"])
        best: Optional[Dict[str, Any]] = None
        best_delta = 9999
        for i, t in enumerate(trades):
            if i in used:
                continue
            if t["side"] != exp["side"]:
                continue
            t_min = _parse_hm(str(t["entry_hm"])[:5])
            delta = abs(t_min - exp_min)
            if delta <= 20 and delta < best_delta:
                best_delta = delta
                best = t
        if best is None:
            rule = ""
            if day == "2026-11-23" and exp["hm"] == "09:30":
                rule = (
                    " Rule: 09:15 SHORT arm; 09:30–09:45 bar had wick touches but every 30s tick "
                    "failed live_spot_within_touch_tolerance (±3 pts) — CHASE BLOCKED; no_entry_before 09:30 "
                    "blocks the crossing bucket."
                )
            elif day == "2026-11-23" and exp["hm"] in ("14:00", "14:30"):
                rule = (
                    " Rule: 14:00 SHORT arm fired but PE retouches in 14:00–14:30 were chased away "
                    "(spot 49–56 pts above dynamic 8 EMA vs ±3 tol); no valid RETOUCH_SEEN."
                )
            print(
                f"• MISS @ {exp['hm']} {exp['side']}: no simulated entry within 20m — "
                f"owner note: {exp['note']}.{rule}"
            )
            continue
        used.add(trades.index(best))
        ent_hm = str(best["entry_hm"])[:5]
        if ent_hm != exp["hm"][:5]:
            print(
                f"• TIME @ {exp['hm']} {exp['side']}: sim {ent_hm} @ {best['entry_spot']:.1f} "
                f"(Δ{ent_hm} vs mark) — exit {best['exit_reason']} {best['exit_hm'][:5]} "
                f"{best['pnl_pts']:+.1f} pts | owner: {exp['note']}"
            )
        elif best["exit_reason"] == "TSL" and abs(best["pnl_pts"]) < 1 and "SL" in exp["note"].upper():
            print(
                f"• EXIT DIFF @ {exp['hm']} {exp['side']}: owner SL on wick; sim {best['exit_reason']} "
                f"{best['exit_hm'][:5]} {best['pnl_pts']:+.1f} pts (breakeven trail after marginal touch). "
                f"{exp['note']}"
            )
        elif best["exit_reason"] not in ("TARGET", "TSL") and "SL" in exp["note"].upper():
            print(f"• OK (SL) @ {exp['hm']} {exp['side']}: sim {best['pnl_pts']:+.1f} pts — {exp['note']}")
        elif best["exit_reason"] in ("TARGET", "TSL") and "+" in exp["note"]:
            print(
                f"• OK @ {exp['hm']} {exp['side']}: {best['exit_reason']} "
                f"{best['pnl_pts']:+.1f} pts exit {best['exit_hm'][:5]} — {exp['note']}"
            )
        else:
            print(
                f"• CHECK @ {exp['hm']} {exp['side']}: sim entry {ent_hm} exit "
                f"{best['exit_reason']} {best['exit_hm'][:5]} {best['pnl_pts']:+.1f} pts "
                f"| owner: {exp['note']}"
            )
    extra = [t for i, t in enumerate(trades) if i not in used]
    for t in extra:
        print(
            f"• EXTRA sim trade {t['entry_hm'][:5]} {t['side']} "
            f"→ {t['exit_reason']} {t['pnl_pts']:+.1f} pts (not in owner mark set)"
        )


def retouch_requires_away_sensitivity(
    session_day: str,
    bars: List[Dict[str, Any]],
    df_15m: pd.DataFrame,
    day_to_1m: Dict[str, pd.DataFrame],
    scanner_cfg: Dict[str, Any],
    market_db: Path,
    baseline_trades: List[Dict[str, Any]],
) -> None:
    alt = wednesday_proto_block()
    alt["retouch_requires_away"] = True
    alt_trades, _ = replay_session(
        session_day, bars, df_15m, day_to_1m, scanner_cfg, market_db, proto_block_override=alt
    )
    if len(alt_trades) != len(baseline_trades) or any(
        (a["entry_hm"], a["side"]) != (b["entry_hm"], b["side"])
        for a, b in zip(alt_trades, baseline_trades)
    ):
        print(
            f"\nNote ({session_day}): retouch_requires_away=True would CHANGE trades "
            f"(baseline {len(baseline_trades)} vs away-mode {len(alt_trades)} entries)."
        )
    else:
        print(f"\nNote ({session_day}): retouch_requires_away=True — no trade list change vs replay cfg.")


def print_cross_vs_any_diff(day: str, cross_trades: List[Dict[str, Any]], any_trades: List[Dict[str, Any]]) -> None:
    print(f"\n=== {day} — Cross only vs Any close (trade list) ===")
    def _key(t):
        return (str(t.get("entry_hm") or "")[:8], t.get("side"), round(float(t.get("entry_spot") or 0), 1))
    cross_set = {_key(t) for t in cross_trades}
    any_set = {_key(t) for t in any_trades}
    only_cross = cross_set - any_set
    only_any = any_set - cross_set
    if not only_cross and not only_any and len(cross_trades) == len(any_trades):
        print("No entry/exit differences in trade list.")
        return
    if only_any:
        print("ONLY under Any close:")
        for k in sorted(only_any):
            print(f"  + {k[0]} {k[1]} @ {k[2]}")
    if only_cross:
        print("ONLY under Cross only:")
        for k in sorted(only_cross):
            print(f"  - {k[0]} {k[1]} @ {k[2]}")
    if cross_trades != any_trades:
        print(f"Counts: cross_only={len(cross_trades)} any_close={len(any_trades)}")


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="EMA8 Prototype spot replay (private config only)")
    parser.add_argument("--arm-mode", choices=("cross_only", "any_close"), default="cross_only")
    parser.add_argument("--compare-arm-modes", action="store_true", help="Run cross_only then any_close and diff")
    parser.add_argument(
        "--late-start",
        metavar="HH:MM",
        default="",
        help="Desk boot time IST — skip session bars before first 15m close after this (e.g. 09:20 → from 09:30)",
    )
    parser.add_argument("--dates", nargs="*", default=list(REPLAY_DAYS))
    args = parser.parse_args()

    market_db = MARKET_DB
    if not market_db.exists():
        print(f"ERROR: {market_db} not found", file=sys.stderr)
        return 1

    late_start_hm = ""
    if args.late_start:
        parts = str(args.late_start).strip()[:5].split(":")
        h, m = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
        bucket_m = ((m // 15) + 1) * 15
        h2, m2 = h, bucket_m
        if bucket_m >= 60:
            h2 += 1
            m2 = 0
        late_start_hm = f"{h2:02d}:{m2:02d}"
        if m % 15 == 0 and m > 0:
            late_start_hm = f"{h:02d}:{m:02d}"

    modes = ("cross_only", "any_close") if args.compare_arm_modes else (args.arm_mode,)

    with tempfile.TemporaryDirectory(prefix="ema8_replay_") as td:
        scanner_cfg = private_scanner_cfg(Path(td))
        for arm_mode in modes:
            print()
            print("=" * 72)
            print(f"ARM MODE: {arm_mode}")
            print("EMA8 Prototype full-day replay — Wednesday live settings (private config)")
            print(f"Market DB: {market_db}")
            print(
                "Config: reentry_after_stop_loss=ON, reentry_same_side=ON, touch_tol=±3, "
                "retouch_requires_away=OFF, arm_until_opposite_close=ON, EOD 15:15, filters OFF/log_only"
            )
            if late_start_hm:
                print(f"Late start: boot {args.late_start} → evaluate from 15m bar open {late_start_hm}")

            cross_baseline: Dict[str, List[Dict[str, Any]]] = {}
            for day in args.dates:
                try:
                    _df1, df15, bars, day1m = load_spot_frames(market_db, day)
                except Exception as exc:
                    print(f"\n{day}: data load failed: {exc}")
                    continue
                n1m = len(day1m.get(day, []))
                start_hm = late_start_hm if (day == "2026-11-23" and late_start_hm) else "09:15"
                print(f"\n--- Session {day} ({n1m} x 1m candles) start_hm={start_hm} ---")
                proto = wednesday_proto_block(arm_mode=arm_mode)
                trades, events = replay_session(
                    day,
                    bars,
                    df15,
                    day1m,
                    scanner_cfg,
                    market_db,
                    proto_block_override=proto,
                    session_start_hm=start_hm,
                )
                print_trade_table(day, trades)
                if arm_mode == "cross_only":
                    cross_baseline[day] = trades
                arms = [e for e in events if e.get("type") == "ARM"]
                if arms:
                    print(f"First ARM events: {arms[:3]}")
                if args.compare_arm_modes and arm_mode == "any_close" and day in cross_baseline:
                    print_cross_vs_any_diff(day, cross_baseline[day], trades)
                elif not args.compare_arm_modes:
                    print_event_audit(day, events)
                    match_owner_diff(day, trades)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())