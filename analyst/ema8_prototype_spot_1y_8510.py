"""1-year NIFTY spot 1m sync + baseline replay analytics for 15m EMA8 prototype."""
from __future__ import annotations

import os
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from analyst.dhan_session_backfill_8510 import fetch_intraday_range, upsert_spot_1m
from analyst.ema8_prototype_spot_replay_8510 import (
    MARKET_DB,
    exit_reason_label,
    rth_bar_counts_in_range,
    scoreboard,
)

LAST_1Y_FROM = "2025-12-09"
LAST_1Y_TO = "2026-12-08"
DHAN_CHUNK_MAX_DAYS = 85
DHAN_CHUNK_PAUSE_SEC = 0.35
SYNC_MIN_BARS = 370
REPLAY_MIN_BARS = 350
FEE_PTS_PER_TRADE = 2.4

EXIT_BUCKETS = ("TARGET", "OPPOSITE_CLOSE", "SL", "EOD")


def last_1y_window() -> Tuple[str, str]:
    return LAST_1Y_FROM, LAST_1Y_TO


def dates_inclusive(from_day: str, to_day: str) -> Tuple[str, ...]:
    start = date.fromisoformat(from_day)
    end = date.fromisoformat(to_day)
    if end < start:
        start, end = end, start
    out: List[str] = []
    cur = start
    while cur <= end:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return tuple(out)


def chunk_calendar_ranges(
    from_day: str,
    to_day: str,
    max_span_days: int = DHAN_CHUNK_MAX_DAYS,
) -> List[Tuple[str, str]]:
    """Inclusive calendar chunks each spanning at most max_span_days."""
    if max_span_days < 1:
        raise ValueError("max_span_days must be >= 1")
    start = date.fromisoformat(from_day)
    end = date.fromisoformat(to_day)
    if end < start:
        start, end = end, start
    chunks: List[Tuple[str, str]] = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=max_span_days - 1), end)
        chunks.append((cur.isoformat(), chunk_end.isoformat()))
        cur = chunk_end + timedelta(days=1)
    return chunks


def _dhan_creds() -> Tuple[str, str, str]:
    return (
        os.environ.get("DHAN_ACCESS_TOKEN", ""),
        os.environ.get("DHAN_CLIENT_ID", ""),
        os.environ.get("DHAN_BASE_URL", "https://api.dhan.co/v2"),
    )


def sync_spot_1y_candles(
    market_db: Any = MARKET_DB,
    from_day: str = LAST_1Y_FROM,
    to_day: str = LAST_1Y_TO,
    *,
    try_dhan: bool = True,
) -> Dict[str, Any]:
    """Audit RTH bars; fetch Dhan chunks (<=85d) when any day in chunk has <370 bars."""
    market_db = market_db or MARKET_DB
    cal_days = dates_inclusive(from_day, to_day)
    counts_before = rth_bar_counts_in_range(market_db, from_day, to_day)
    chunks = chunk_calendar_ranges(from_day, to_day)
    tok, cid, base = _dhan_creds()
    fetch_log: List[Dict[str, Any]] = []
    if try_dhan and tok and cid:
        for c_from, c_to in chunks:
            span_days = dates_inclusive(c_from, c_to)
            need = any(counts_before.get(d, 0) < SYNC_MIN_BARS for d in span_days)
            if not need:
                fetch_log.append({"from": c_from, "to": c_to, "skipped": True, "reason": "local_ok"})
                continue
            ok, rows, err = fetch_intraday_range(
                base_url=base,
                access_token=tok,
                client_id=cid,
                from_day=c_from,
                to_day=c_to,
            )
            upserted = upsert_spot_1m(market_db, rows) if ok and rows else 0
            fetch_log.append(
                {
                    "from": c_from,
                    "to": c_to,
                    "ok": ok,
                    "rows": len(rows),
                    "upserted": upserted,
                    "error": err,
                }
            )
            counts_before = rth_bar_counts_in_range(market_db, from_day, to_day)
            time.sleep(DHAN_CHUNK_PAUSE_SEC)
    elif try_dhan:
        fetch_log.append({"error": "dhan_credentials_missing"})

    counts = rth_bar_counts_in_range(market_db, from_day, to_day)
    valid_sessions = [d for d in cal_days if counts.get(d, 0) >= REPLAY_MIN_BARS]
    weak = [d for d in cal_days if 0 < counts.get(d, 0) < SYNC_MIN_BARS]
    return {
        "from_day": from_day,
        "to_day": to_day,
        "calendar_days": len(cal_days),
        "valid_sessions": valid_sessions,
        "valid_session_count": len(valid_sessions),
        "incomplete_sessions": weak,
        "bar_counts": counts,
        "dhan_chunks": len(chunks),
        "fetch_log": fetch_log,
    }


def baseline_replay_config():
    from analyst.ema8_prototype_spot_replay_8510 import CONFIG_A, CONFIG_BASELINE, ReplayConfig

    return ReplayConfig(
        name=CONFIG_A.name,
        arm_mode=CONFIG_BASELINE.arm_mode,
        touch_tol_pts=CONFIG_A.touch_tol_pts,
        target_pts=CONFIG_A.target_pts,
        sl_pts=CONFIG_A.sl_pts,
        square_off_time=CONFIG_A.square_off_time,
        trailing_mode=CONFIG_A.trailing_mode,
        trail_after_target_enabled=CONFIG_A.trail_after_target_enabled,
        cutoff_enabled=CONFIG_BASELINE.cutoff_enabled,
        cutoff_hhmm=CONFIG_BASELINE.cutoff_hhmm,
        chop_box_cooldown_enabled=CONFIG_BASELINE.chop_box_cooldown_enabled,
        chop_box_range_pts=CONFIG_BASELINE.chop_box_range_pts,
        be_lock_trigger_pts=CONFIG_BASELINE.be_lock_trigger_pts,
        be_lock_offset_pts=CONFIG_BASELINE.be_lock_offset_pts,
    )


def trade_pnl_stats(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    pts = [float(t.get("spot_pts") or 0) for t in trades]
    sb = scoreboard(trades)
    gross_profit = round(sum(p for p in pts if p > 0), 2)
    gross_loss = round(sum(abs(p) for p in pts if p < 0), 2)
    net = float(sb["total_spot_pts"])
    pf = round(gross_profit / gross_loss, 3) if gross_loss > 0 else None
    post_fee = round(net - FEE_PTS_PER_TRADE * int(sb["trades"]), 2)
    t_stat, p_val = student_t_test(pts)
    return {
        "trades": sb["trades"],
        "wins": sb["wins"],
        "losses": sb["losses"],
        "win_rate_pct": sb["win_rate_pct"],
        "gross_profit_pts": gross_profit,
        "gross_loss_pts": gross_loss,
        "net_spot_pts": net,
        "post_fee_net_pts": post_fee,
        "avg_pts_per_trade": sb["avg_spot_pts"],
        "profit_factor": pf,
        "max_drawdown_pts": sb["max_drawdown_pts"],
        "student_t": t_stat,
        "p_value": p_val,
    }


def student_t_test(pts: Sequence[float]) -> Tuple[Optional[float], Optional[float]]:
    if len(pts) < 2:
        return None, None
    try:
        from scipy import stats

        res = stats.ttest_1samp(list(pts), popmean=0.0, alternative="two-sided")
        return round(float(res.statistic), 4), round(float(res.pvalue), 6)
    except Exception:
        return None, None


def monthly_breakdown(
    trades: List[Dict[str, Any]],
    valid_sessions: List[str],
) -> List[Dict[str, Any]]:
    sessions_by_month: Dict[str, int] = {}
    for d in valid_sessions:
        ym = d[:7]
        sessions_by_month[ym] = sessions_by_month.get(ym, 0) + 1
    months = sorted({d[:7] for d in valid_sessions} | {t.get("date", "")[:7] for t in trades if t.get("date")})
    rows: List[Dict[str, Any]] = []
    for ym in months:
        if not ym:
            continue
        month_trades = [t for t in trades if str(t.get("date") or "").startswith(ym)]
        st = trade_pnl_stats(month_trades)
        rows.append(
            {
                "month": ym,
                "sessions": sessions_by_month.get(ym, 0),
                "trades": st["trades"],
                "wins": st["wins"],
                "losses": st["losses"],
                "win_rate_pct": st["win_rate_pct"],
                "gross_net_pts": st["net_spot_pts"],
                "post_fee_net_pts": st["post_fee_net_pts"],
                "profit_factor": st["profit_factor"],
                "max_drawdown_pts": st["max_drawdown_pts"],
            }
        )
    return rows


def side_exit_breakdown(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    sides = {"CE": 0, "PE": 0}
    for t in trades:
        s = str(t.get("side") or "").upper()
        if s in sides:
            sides[s] += 1
    exits = {k: 0 for k in EXIT_BUCKETS}
    other = 0
    for t in trades:
        label = exit_reason_label(str(t.get("raw_exit_reason") or t.get("exit_reason") or ""))
        if label in ("TSL", "BE_LOCK_HIT"):
            label = "SL"
        if label in exits:
            exits[label] += 1
        else:
            other += 1
    return {"side": sides, "exit_reason": exits, "exit_other": other}


def build_1y_report(
    trades: List[Dict[str, Any]],
    valid_sessions: List[str],
    sync_meta: Dict[str, Any],
) -> Dict[str, Any]:
    agg = trade_pnl_stats(trades)
    return {
        "window": {"from": LAST_1Y_FROM, "to": LAST_1Y_TO, "preset": "baseline"},
        "sync": sync_meta,
        "valid_sessions": len(valid_sessions),
        "aggregate": {**agg, "valid_sessions": len(valid_sessions)},
        "monthly": monthly_breakdown(trades, valid_sessions),
        "side_exit": side_exit_breakdown(trades),
        "trades": trades,
    }


def print_1y_tables(report: Dict[str, Any]) -> None:
    agg = report.get("aggregate") or {}
    pf = agg.get("profit_factor")
    pf_s = f"{pf:.3f}" if pf is not None else "—"
    t_s = agg.get("student_t")
    p_s = agg.get("p_value")
    t_disp = f"{t_s:.4f}" if t_s is not None else "—"
    p_disp = f"{p_s:.6f}" if p_s is not None else "—"
    print("\n" + "=" * 100)
    print("Table 1 — 1-Year Aggregate Scorecard (Baseline, spot-only, sec_id=13)")
    print("=" * 100)
    print(f"Valid Sessions     : {agg.get('valid_sessions', 0)}")
    print(f"Total Trades       : {agg.get('trades', 0)}")
    print(f"Wins / Losses      : {agg.get('wins', 0)} / {agg.get('losses', 0)}")
    print(f"Win Rate %         : {agg.get('win_rate_pct', 0)}")
    print(f"Gross Profit Pts   : {agg.get('gross_profit_pts', 0):+.2f}")
    print(f"Gross Loss Pts     : {agg.get('gross_loss_pts', 0):.2f}")
    print(f"Net Spot Pts       : {agg.get('net_spot_pts', 0):+.2f}")
    print(f"Post-Fee Net Pts   : {agg.get('post_fee_net_pts', 0):+.2f}")
    print(f"Avg Pts / Trade    : {agg.get('avg_pts_per_trade', 0):+.2f}")
    print(f"Profit Factor      : {pf_s}")
    print(f"Max Drawdown Pts   : {agg.get('max_drawdown_pts', 0):.2f}")
    print(f"Student t / p-value: {t_disp} / {p_disp}")

    print("\n" + "=" * 100)
    print("Table 2 — Month-by-Month Breakdown")
    print("=" * 100)
    hdr = (
        f"{'Month':<8} | {'Sess':>4} | {'Tr':>4} | {'W/L':>7} | {'Win%':>6} | "
        f"{'Gross Net':>10} | {'PostFee':>10} | {'PF':>6} | {'MaxDD':>7}"
    )
    print(hdr)
    print("-" * len(hdr))
    for row in report.get("monthly") or []:
        mpf = row.get("profit_factor")
        mpf_s = f"{mpf:.3f}" if mpf is not None else "—"
        print(
            f"{row.get('month', ''):<8} | {row.get('sessions', 0):>4} | {row.get('trades', 0):>4} | "
            f"{row.get('wins', 0)}/{row.get('losses', 0)} | {row.get('win_rate_pct', 0):>5.1f}% | "
            f"{row.get('gross_net_pts', 0):+10.2f} | {row.get('post_fee_net_pts', 0):+10.2f} | "
            f"{mpf_s:>6} | {row.get('max_drawdown_pts', 0):7.2f}"
        )

    se = report.get("side_exit") or {}
    print("\n" + "=" * 100)
    print("Table 3 — Side & Exit-Reason Breakdown")
    print("=" * 100)
    sides = se.get("side") or {}
    print(f"CE trades: {sides.get('CE', 0)}  |  PE trades: {sides.get('PE', 0)}")
    exits = se.get("exit_reason") or {}
    print(
        f"TARGET: {exits.get('TARGET', 0)}  |  OPPOSITE_CLOSE: {exits.get('OPPOSITE_CLOSE', 0)}  |  "
        f"SL: {exits.get('SL', 0)}  |  EOD: {exits.get('EOD', 0)}  |  Other: {se.get('exit_other', 0)}"
    )


def write_1y_report_md(report: Dict[str, Any], path: Any) -> None:
    from pathlib import Path

    path = Path(path)
    md = path.with_suffix(".md")
    agg = report.get("aggregate") or {}
    lines = [
        "# 15m EMA8 Prototype — 1-Year Baseline Spot Replay",
        "",
        f"Window: **{LAST_1Y_FROM}** → **{LAST_1Y_TO}**",
        f"Valid NSE sessions: **{report.get('valid_sessions', 0)}**",
        "",
        "## Table 1 — Aggregate",
        "",
    ]
    for k, v in agg.items():
        lines.append(f"- **{k}**: {v}")
    lines.extend(["", "## Table 2 — Monthly", ""])
    lines.append("| Month | Sessions | Trades | W/L | Win % | Gross Net | Post-fee | PF | Max DD |")
    lines.append("|-------|----------|--------|-----|-------|-----------|----------|-----|--------|")
    for row in report.get("monthly") or []:
        pf = row.get("profit_factor")
        pf_s = f"{pf:.3f}" if pf is not None else "—"
        lines.append(
            f"| {row.get('month')} | {row.get('sessions')} | {row.get('trades')} | "
            f"{row.get('wins')}/{row.get('losses')} | {row.get('win_rate_pct')}% | "
            f"{row.get('gross_net_pts'):+.2f} | {row.get('post_fee_net_pts'):+.2f} | {pf_s} | "
            f"{row.get('max_drawdown_pts'):.2f} |"
        )
    se = report.get("side_exit") or {}
    lines.extend(["", "## Table 3 — Side & Exit", ""])
    lines.append(f"- CE: {(se.get('side') or {}).get('CE', 0)}")
    lines.append(f"- PE: {(se.get('side') or {}).get('PE', 0)}")
    for k, v in (se.get("exit_reason") or {}).items():
        lines.append(f"- {k}: {v}")
    md.write_text("\n".join(lines), encoding="utf-8")


def run_last_1y_baseline_replay(*, try_dhan: bool = True) -> Dict[str, Any]:
    from analyst.ema8_prototype_spot_replay_api_8510 import run_spot_replay_core

    sync_meta = sync_spot_1y_candles(try_dhan=try_dhan)
    days = tuple(sync_meta["valid_sessions"])
    print(
        f"\n[1Y] Calendar days {sync_meta['calendar_days']} | "
        f"valid NSE sessions (>{REPLAY_MIN_BARS - 1} RTH bars): {len(days)}"
    )
    if sync_meta.get("incomplete_sessions"):
        print(
            f"[1Y] Sessions with partial data (<{SYNC_MIN_BARS} bars): "
            f"{len(sync_meta['incomplete_sessions'])}"
        )
    cfg = baseline_replay_config()
    rep = run_spot_replay_core(days, configs=(cfg,), source="local", compare_dhan=False)
    trades = list((rep.get("configs") or {}).get(cfg.name, {}).get("all_trades") or [])
    report = build_1y_report(trades, list(days), sync_meta)
    report["session_audits"] = rep.get("session_audits") or {}
    return report