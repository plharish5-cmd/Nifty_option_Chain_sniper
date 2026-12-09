#!/usr/bin/env python3
"""Spot-only 15m 8 EMA Prototype replay (EMA8_PROTOTYPE) — no options required."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyst.ema8_prototype_spot_replay_8510 import (  # noqa: E402
    CONFIG_A,
    CONFIG_B,
    MARKET_DB,
    REPLAY_DAYS_DEFAULT,
    ReplayConfig,
    format_ts_ist,
    scoreboard,
    session_ohlc_from_sqlite,
)
from analyst.ema8_prototype_spot_replay_api_8510 import run_spot_replay_core  # noqa: E402

REPLAY_DAYS = REPLAY_DAYS_DEFAULT
REPORT_JSON = ROOT / "data/replay_ema8_prototype_15m_dec03_08.json"
REPORT_NOV_JSON = ROOT / "data/replay_ema8_prototype_15m_nov2026.json"
REPORT_1Y_JSON = ROOT / "data/replay_ema8_prototype_15m_1y.json"
REPORT_1Y_ABLATION_JSON = ROOT / "data/replay_ema8_prototype_15m_1y_ablation.json"

NOV_2026_REGULAR_DAYS: Tuple[str, ...] = (
    "2026-11-02",
    "2026-11-03",
    "2026-11-04",
    "2026-11-05",
    "2026-11-06",
    "2026-11-09",
    "2026-11-11",
    "2026-11-12",
    "2026-11-13",
    "2026-11-16",
    "2026-11-17",
    "2026-11-18",
    "2026-11-19",
    "2026-11-20",
    "2026-11-23",
    "2026-11-25",
    "2026-11-26",
    "2026-11-27",
    "2026-11-30",
)

FEE_PTS_PER_TRADE = 2.4
MIN_SESSION_BARS = 350


def parse_date_list(raw: Sequence[str]) -> Tuple[str, ...]:
    """Accept YYYY-MM-DD tokens; commas inside a token are split."""
    out: List[str] = []
    for chunk in raw or ():
        for part in str(chunk).replace(",", " ").split():
            part = part.strip()
            if part:
                out.append(part)
    # preserve order, drop dupes
    seen: set[str] = set()
    ordered: List[str] = []
    for d in out:
        if d not in seen:
            seen.add(d)
            ordered.append(d)
    return tuple(ordered)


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


def resolve_replay_days(args: argparse.Namespace) -> Tuple[str, ...]:
    if getattr(args, "last_1y", False):
        from analyst.ema8_prototype_spot_1y_8510 import dates_inclusive, last_1y_window

        fd, td = last_1y_window()
        return dates_inclusive(fd, td)
    if getattr(args, "dates", None):
        return parse_date_list(args.dates)
    if getattr(args, "from_date", None) or getattr(args, "to_date", None):
        fd = args.from_date or args.to_date
        td = args.to_date or args.from_date
        return dates_inclusive(fd, td)
    return REPLAY_DAYS


def _audit_entry(audit: Any) -> Dict[str, Any]:
    if isinstance(audit, dict):
        return audit
    return {}


def iter_session_audits(
    session_audits: Any,
    days: Iterable[str],
) -> List[Tuple[str, Dict[str, Any]]]:
    """Normalize session_audits (dict by date, or legacy list) for printing."""
    if isinstance(session_audits, dict):
        return [(d, _audit_entry(session_audits.get(d))) for d in days]
    if isinstance(session_audits, list):
        out: List[Tuple[str, Dict[str, Any]]] = []
        for item in session_audits:
            if isinstance(item, dict):
                day = str(item.get("session_day") or item.get("date") or "")
                out.append((day, item))
        return out
    return [(d, {}) for d in days]


def print_candle_audit_table(days: Tuple[str, ...], session_audits: Any, *, title: str) -> None:
    print(f"\n{'=' * 96}\n{title}\n{'=' * 96}")
    hdr = (
        f"{'Date':<12} | {'Bars':>5} | {'First (IST)':^22} | {'Last (IST)':^22} | "
        f"{'Open':>10} | {'High':>10} | {'Low':>10} | {'Close':>10} | Source"
    )
    print(hdr)
    print("-" * len(hdr))
    for day, audit in iter_session_audits(session_audits, days):
        loc = audit.get("local_ohlc") or audit.get("candle_audit") or {}
        if isinstance(loc, dict) and day in loc and isinstance(loc[day], dict):
            loc = loc[day]
        bc = loc.get("bar_count", "?")
        flag = " !" if isinstance(bc, int) and bc < MIN_SESSION_BARS else ""
        print(
            f"{day:<12} | {str(bc):>5}{flag} | {format_ts_ist(loc.get('ts_first')):^22} | "
            f"{format_ts_ist(loc.get('ts_last')):^22} | "
            f"{loc.get('open', '?'):>10} | {loc.get('high', '?'):>10} | "
            f"{loc.get('low', '?'):>10} | {loc.get('close', '?'):>10} | "
            f"{audit.get('replay_data_source') or audit.get('data_source') or 'local'}"
        )


def audit_and_backfill_sessions(
    days: Tuple[str, ...],
    market_db: Path = MARKET_DB,
    *,
    try_dhan: bool = True,
) -> Dict[str, Any]:
    """Per-day SQLite OHLC audit; optional Dhan upsert when bars are missing."""
    from analyst.dhan_session_backfill_8510 import fetch_intraday_1m, upsert_spot_1m

    tok = os.environ.get("DHAN_ACCESS_TOKEN", "")
    cid = os.environ.get("DHAN_CLIENT_ID", "")
    base = os.environ.get("DHAN_BASE_URL", "https://api.dhan.co/v2")
    summary: Dict[str, Any] = {"days": list(days), "per_day": {}, "backfilled": []}
    for session_day in days:
        try:
            loc = session_ohlc_from_sqlite(market_db, session_day)
        except Exception as exc:
            loc = {"bar_count": 0, "error": str(exc)}
        bc = int(loc.get("bar_count") or 0)
        note = ""
        if bc < MIN_SESSION_BARS and try_dhan and tok and cid:
            ok, rows, err = fetch_intraday_1m(
                base_url=base,
                access_token=tok,
                client_id=cid,
                session_day=session_day,
            )
            if ok and rows:
                upsert_spot_1m(market_db, rows)
                loc = session_ohlc_from_sqlite(market_db, session_day)
                bc = int(loc.get("bar_count") or 0)
                summary["backfilled"].append(session_day)
                note = f"backfilled {len(rows)} bars"
            else:
                note = err or "dhan_fetch_failed"
        elif bc < MIN_SESSION_BARS and try_dhan and not (tok and cid):
            note = "dhan_token_missing"
        summary["per_day"][session_day] = {"local_ohlc": loc, "note": note}
    return summary


def print_session_audit(session_day: str, data_source: str, audit: Dict[str, Any]) -> None:
    loc = audit.get("local_ohlc") or {}
    print(
        f"\n[CANDLE AUDIT] {session_day} | replay_source={data_source} | "
        f"sqlite={audit.get('sqlite_path')} | sec_id=13 (NIFTY 50 IDX_I INDEX)"
    )
    print(
        f"  SQLite session 1m | bars={loc.get('bar_count')} | "
        f"first={format_ts_ist(loc.get('ts_first'))} | last={format_ts_ist(loc.get('ts_last'))} | "
        f"O={loc.get('open')} H={loc.get('high')} L={loc.get('low')} C={loc.get('close')}"
    )
    dhan = audit.get("dhan_ohlc")
    if dhan:
        print(
            f"  DhanHQ POST /v2/charts/intraday | bars={dhan.get('bar_count')} | "
            f"first={format_ts_ist(dhan.get('ts_first'))} | last={format_ts_ist(dhan.get('ts_last'))} | "
            f"O={dhan.get('open')} H={dhan.get('high')} L={dhan.get('low')} C={dhan.get('close')}"
        )
        delta = audit.get("ohlc_delta") or {}
        print(
            f"  Δ (Dhan − SQLite) | dO={delta.get('d_open')} dH={delta.get('d_high')} "
            f"dL={delta.get('d_low')} dC={delta.get('d_close')} | bar_count local/dhan="
            f"{delta.get('bars_local')}/{delta.get('bars_dhan')}"
        )
    elif audit.get("dhan_fetch_error"):
        print(f"  Dhan compare skipped/failed: {audit.get('dhan_fetch_error')}")


def print_trade_rows(
    config_name: str,
    day: str,
    trades: List[Dict[str, Any]],
    *,
    row_offset: int = 0,
    cum_start: float = 0.0,
) -> float:
    print(f"\n── {config_name} │ {day} │ Spot-only trades ──")
    hdr = (
        f"{'#':>3} | {'Date':<10} | {'Side':^4} | {'Entry Time':^12} | {'8 EMA':>9} | "
        f"{'Entry Spot':>10} | {'Exit Time':^12} | {'Exit Spot':>10} | {'P&L Pts':>8} | "
        f"{'Cum Pts':>8} | Exit Reason"
    )
    print(hdr)
    print("-" * len(hdr))
    cum = float(cum_start)
    for i, t in enumerate(trades, 1):
        cum += float(t["spot_pts"])
        print(
            f"{row_offset + i:3d} | {t['date']:<10} | {t['side']:^4} | {t['entry_time_ist']:^12} | "
            f"{t['ema8_level']:9.2f} | {t['spot_entry']:10.2f} | {t['exit_time_ist']:^12} | "
            f"{t['spot_exit']:10.2f} | {t['spot_pts']:+8.2f} | {cum:+8.2f} | {t['exit_reason']}"
        )
    sb = scoreboard(trades)
    print(
        f"  Day totals: Trades={sb['trades']} W/L={sb['wins']}/{sb['losses']} "
        f"Win%={sb['win_rate_pct']}% Σ={sb['total_spot_pts']:+.1f} "
        f"Avg={sb['avg_spot_pts']:+.1f} Best={sb['best_trade']:+.1f} "
        f"Worst={sb['worst_trade']:+.1f} MaxDD={sb['max_drawdown_pts']:.1f}"
    )
    return cum


def ablation_presets() -> List[Tuple[str, ReplayConfig]]:
    from analyst.ema8_prototype_spot_replay_8510 import CONFIG_BASELINE, CONFIG_IMPROVED

    return [
        ("(a) Baseline", CONFIG_BASELINE),
        ("(b) Default Improved", CONFIG_IMPROVED),
        (
            "(c) Improved + BE=25",
            ReplayConfig(
                name="BE25",
                cutoff_enabled=True,
                chop_box_cooldown_enabled=True,
                be_lock_trigger_pts=25.0,
            ),
        ),
        (
            "(d) Improved + BE=30",
            ReplayConfig(
                name="BE30",
                cutoff_enabled=True,
                chop_box_cooldown_enabled=True,
                be_lock_trigger_pts=30.0,
            ),
        ),
    ]


def preset_to_run_config(rc: ReplayConfig) -> ReplayConfig:
    return ReplayConfig(
        name=CONFIG_A.name,
        trailing_mode=CONFIG_A.trailing_mode,
        trail_after_target_enabled=CONFIG_A.trail_after_target_enabled,
        arm_mode=rc.arm_mode,
        touch_tol_pts=rc.touch_tol_pts,
        square_off_time=rc.square_off_time,
        cutoff_enabled=rc.cutoff_enabled,
        cutoff_hhmm=rc.cutoff_hhmm,
        chop_box_cooldown_enabled=rc.chop_box_cooldown_enabled,
        chop_box_range_pts=rc.chop_box_range_pts,
        be_lock_trigger_pts=rc.be_lock_trigger_pts,
        be_lock_offset_pts=rc.be_lock_offset_pts,
    )


def metrics_from_trades(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    sb = scoreboard(trades)
    pts = [float(t.get("spot_pts") or 0) for t in trades]
    gross_profit = round(sum(p for p in pts if p > 0), 2)
    gross_loss = round(sum(abs(p) for p in pts if p < 0), 2)
    net = float(sb["total_spot_pts"])
    pf = round(gross_profit / gross_loss, 3) if gross_loss > 0 else None
    post_fee = round(net - FEE_PTS_PER_TRADE * int(sb["trades"]), 2)
    return {
        "preset": "",
        "trades": sb["trades"],
        "wins": sb["wins"],
        "losses": sb["losses"],
        "win_rate_pct": sb["win_rate_pct"],
        "gross_profit_pts": gross_profit,
        "gross_loss_pts": gross_loss,
        "net_spot_pts": net,
        "post_fee_net_pts": post_fee,
        "profit_factor": pf,
        "max_drawdown_pts": sb["max_drawdown_pts"],
    }


def print_ablation_summary_table(title: str, rows: List[Dict[str, Any]]) -> None:
    print(f"\n{'=' * 120}")
    print(title)
    print("=" * 120)
    hdr = (
        f"{'Preset':<28} | {'Tr':>4} | {'W/L':>7} | {'Win%':>6} | "
        f"{'Gross+':>8} | {'Gross-':>8} | {'Net':>9} | {'PostFee':>9} | {'PF':>6} | {'MaxDD':>7}"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        pf = r.get("profit_factor")
        pf_s = f"{pf:.3f}" if pf is not None else "—"
        print(
            f"{r.get('preset', ''):<28} | {r.get('trades', 0):>4} | "
            f"{r.get('wins', 0)}/{r.get('losses', 0)} | {r.get('win_rate_pct', 0):>5.1f}% | "
            f"{r.get('gross_profit_pts', 0):+8.2f} | {r.get('gross_loss_pts', 0):8.2f} | "
            f"{r.get('net_spot_pts', 0):+9.2f} | {r.get('post_fee_net_pts', 0):+9.2f} | "
            f"{pf_s:>6} | {r.get('max_drawdown_pts', 0):7.2f}"
        )


def print_nov_vs_dec_comparison(nov_rows: List[Dict[str, Any]], dec_rows: List[Dict[str, Any]]) -> None:
    print(f"\n{'=' * 100}")
    print("November 2026 vs December 03–08 2026 — Net spot pts by preset")
    print("=" * 100)
    print(f"{'Preset':<28} | {'Nov Net':>10} | {'Dec Net':>10} | {'Δ (Nov−Dec)':>12}")
    print("-" * 70)
    dec_by = {r["preset"]: r for r in dec_rows}
    for nr in nov_rows:
        preset = nr["preset"]
        dr = dec_by.get(preset) or {}
        nov_n = float(nr.get("net_spot_pts") or 0)
        dec_n = float(dr.get("net_spot_pts") or 0)
        print(f"{preset:<28} | {nov_n:+10.2f} | {dec_n:+10.2f} | {nov_n - dec_n:+12.2f}")


def run_spot_replay(
    days: Tuple[str, ...] = REPLAY_DAYS,
    configs: Tuple[ReplayConfig, ...] = (CONFIG_A, CONFIG_B),
    *,
    source: str = "auto",
    compare_dhan: bool = True,
) -> Dict[str, Any]:
    report = run_spot_replay_core(
        days,
        configs=configs,
        source=source,
        compare_dhan=compare_dhan,
    )
    session_audits = report.get("session_audits") or {}
    for day, audit in iter_session_audits(session_audits, days):
        src = str(audit.get("replay_data_source") or "unknown")
        print_session_audit(day, src, audit)

    for rc in configs:
        print(f"\n{'='*72}\nCONFIG: {rc.name}\n{'='*72}")
        block = (report.get("configs") or {}).get(rc.name) or {}
        cum_all = 0.0
        trade_num = 0
        for day in days:
            day_block = (block.get("per_day") or {}).get(day) or {}
            audit = _audit_entry((session_audits or {}).get(day) if isinstance(session_audits, dict) else {})
            src = str(audit.get("replay_data_source") or "unknown")
            print(f"[{day}] data_source={src}")
            day_trades = list(day_block.get("trades") or [])
            cum_all = print_trade_rows(
                rc.name, day, day_trades, row_offset=trade_num, cum_start=cum_all
            )
            trade_num += len(day_trades)
        sb = block.get("scoreboard_4day") or {}
        print(
            f"\n▶ {rc.name} — aggregate: Trades={sb.get('trades')} "
            f"Win%={sb.get('win_rate_pct')}% Σ={sb.get('total_spot_pts'):+.1f} "
            f"Avg={sb.get('avg_spot_pts'):+.1f} MaxDD={sb.get('max_drawdown_pts'):.1f}"
        )
    return report


def run_ablation(
    days: Tuple[str, ...] = REPLAY_DAYS,
    source: str = "local",
    *,
    save_path: Optional[Path] = None,
    combined_days: Optional[Tuple[str, ...]] = None,
    dec_compare_days: Optional[Tuple[str, ...]] = None,
    audit_preflight: bool = False,
) -> Dict[str, Any]:
    if audit_preflight:
        pre = audit_and_backfill_sessions(days, try_dhan=source in ("auto", "dhan"))
        print_candle_audit_table(days, pre.get("per_day"), title="Pre-flight candle audit (SQLite)")
        if pre.get("backfilled"):
            print("Dhan backfill upserted:", ", ".join(pre["backfilled"]))

    presets = ablation_presets()
    print(f"\n=== 1m MFE ablation (Fixed 40/40, sec_id=13) | {len(days)} session(s) ===")
    nov_or_main_rows: List[Dict[str, Any]] = []
    ablation_reports: Dict[str, Any] = {}

    for label, rc in presets:
        cfg = preset_to_run_config(rc)
        rep = run_spot_replay_core(days, configs=(cfg,), source=source, compare_dhan=False)
        block = (rep.get("configs") or {}).get(CONFIG_A.name) or {}
        trades = list(block.get("all_trades") or [])
        m = metrics_from_trades(trades)
        m["preset"] = label
        m["config_label"] = rc.name
        nov_or_main_rows.append(m)
        ablation_reports[label] = {"metrics": m, "report": rep}
        print(
            f"{label}: Trades={m['trades']} Win%={m['win_rate_pct']}% "
            f"Net={m['net_spot_pts']:+.2f} PostFee={m['post_fee_net_pts']:+.2f} MaxDD={m['max_drawdown_pts']}"
        )

    print_ablation_summary_table(
        f"Ablation summary — {days[0]} … {days[-1]} ({len(days)} sessions)",
        nov_or_main_rows,
    )

    combined_rows: List[Dict[str, Any]] = []
    dec_rows: List[Dict[str, Any]] = []
    if combined_days:
        print(f"\n=== Combined window ({len(combined_days)} sessions) ===")
        for label, rc in presets:
            cfg = preset_to_run_config(rc)
            rep = run_spot_replay_core(combined_days, configs=(cfg,), source=source, compare_dhan=False)
            trades = list((rep.get("configs") or {}).get(CONFIG_A.name, {}).get("all_trades") or [])
            m = metrics_from_trades(trades)
            m["preset"] = label
            combined_rows.append(m)
        print_ablation_summary_table("Combined Nov + Dec summary", combined_rows)

    if dec_compare_days:
        for label, rc in presets:
            cfg = preset_to_run_config(rc)
            rep = run_spot_replay_core(dec_compare_days, configs=(cfg,), source=source, compare_dhan=False)
            trades = list((rep.get("configs") or {}).get(CONFIG_A.name, {}).get("all_trades") or [])
            m = metrics_from_trades(trades)
            m["preset"] = label
            dec_rows.append(m)
        print_nov_vs_dec_comparison(nov_or_main_rows, dec_rows)

    out: Dict[str, Any] = {
        "window": {"days": list(days), "sessions": len(days)},
        "source": source,
        "fee_pts_per_trade": FEE_PTS_PER_TRADE,
        "summary": nov_or_main_rows,
        "presets_full": ablation_reports,
    }
    if combined_days:
        out["combined_window"] = {"days": list(combined_days), "sessions": len(combined_days), "summary": combined_rows}
    if dec_compare_days:
        out["december_compare"] = {"days": list(dec_compare_days), "summary": dec_rows}

    if save_path:
        write_ablation_report(out, save_path, session_audits_from=ablation_reports)
    return out


def write_report(report: Dict[str, Any], path: Path = REPORT_JSON) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md = path.with_suffix(".md")
    lines = [
        "# 8 EMA Prototype 15m Spot Replay",
        "",
        f"Days: {', '.join(report.get('days') or [])}",
        "",
    ]
    for name, block in (report.get("configs") or {}).items():
        sb = block.get("scoreboard_4day") or {}
        lines.append(f"## {name}")
        lines.append(
            f"- Trades **{sb.get('trades', 0)}** · Win rate **{sb.get('win_rate_pct', 0)}%** · "
            f"Total **{sb.get('total_spot_pts', 0):+.1f}** spot pts · Max DD **{sb.get('max_drawdown_pts', 0):.1f}**"
        )
        lines.append("")
    md.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nSaved: {path}\nSaved: {md}")


def write_ablation_report(
    ablation: Dict[str, Any],
    path: Path,
    *,
    session_audits_from: Optional[Dict[str, Any]] = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Attach session audits from first preset run (same candles for all presets)
    if session_audits_from:
        first = next(iter(session_audits_from.values()), {})
        rep = first.get("report") or {}
        ablation["session_audits"] = rep.get("session_audits") or {}
    path.write_text(json.dumps(ablation, indent=2, default=str), encoding="utf-8")
    md = path.with_suffix(".md")
    lines = [
        "# 15m EMA8 Prototype — 1m MFE ablation",
        "",
        f"Sessions: **{ablation.get('window', {}).get('sessions', 0)}**",
        "",
        "## Summary",
        "",
        "| Preset | Trades | W/L | Win % | Gross + | Gross − | Net | Post-fee | PF | Max DD |",
        "|--------|--------|-----|-------|---------|---------|-----|----------|----|--------|",
    ]
    for r in ablation.get("summary") or []:
        pf = r.get("profit_factor")
        pf_s = f"{pf:.3f}" if pf is not None else "—"
        lines.append(
            f"| {r.get('preset')} | {r.get('trades')} | {r.get('wins')}/{r.get('losses')} | "
            f"{r.get('win_rate_pct')}% | {r.get('gross_profit_pts'):+.2f} | {r.get('gross_loss_pts'):.2f} | "
            f"{r.get('net_spot_pts'):+.2f} | {r.get('post_fee_net_pts'):+.2f} | {pf_s} | "
            f"{r.get('max_drawdown_pts'):.2f} |"
        )
    comb = (ablation.get("combined_window") or {}).get("summary") or []
    if comb:
        lines.extend(["", "## Combined Nov + Dec", ""])
        lines.append(
            "| Preset | Trades | W/L | Win % | Gross + | Gross − | Net | Post-fee | PF | Max DD |"
        )
        lines.append("|--------|--------|-----|-------|---------|---------|-----|----------|----|--------|")
        for r in comb:
            pf = r.get("profit_factor")
            pf_s = f"{pf:.3f}" if pf is not None else "—"
            lines.append(
                f"| {r.get('preset')} | {r.get('trades')} | {r.get('wins')}/{r.get('losses')} | "
                f"{r.get('win_rate_pct')}% | {r.get('gross_profit_pts'):+.2f} | {r.get('gross_loss_pts'):.2f} | "
                f"{r.get('net_spot_pts'):+.2f} | {r.get('post_fee_net_pts'):+.2f} | {pf_s} | "
                f"{r.get('max_drawdown_pts'):.2f} |"
            )
    dec = (ablation.get("december_compare") or {}).get("summary") or []
    nov = ablation.get("summary") or []
    if dec and nov:
        lines.extend(["", "## Nov vs Dec net (spot pts)", ""])
        lines.append("| Preset | Nov net | Dec net | Δ |")
        lines.append("|--------|---------|---------|---|")
        dec_by = {r["preset"]: r for r in dec}
        for nr in nov:
            dr = dec_by.get(nr["preset"]) or {}
            lines.append(
                f"| {nr.get('preset')} | {nr.get('net_spot_pts'):+.2f} | "
                f"{dr.get('net_spot_pts', 0):+.2f} | {float(nr.get('net_spot_pts', 0)) - float(dr.get('net_spot_pts', 0)):+.2f} |"
            )
    md.write_text("\n".join(lines), encoding="utf-8")
    audits = ablation.get("session_audits") or {}
    if audits:
        print_candle_audit_table(
            tuple(ablation.get("window", {}).get("days") or []),
            audits,
            title="Session candle audit (attached to saved report)",
        )
    print(f"\nSaved: {path}\nSaved: {md}")


def run_structural_ablation_1y_report() -> int:
    import json

    from analyst.ema8_prototype_spot_1y_8510 import (
        LAST_1Y_FROM,
        LAST_1Y_TO,
        REPLAY_MIN_BARS,
        dates_inclusive,
        print_structural_ablation_table,
        run_structural_ablation_1y,
        write_structural_ablation_md,
    )
    from analyst.ema8_prototype_spot_replay_8510 import MARKET_DB, rth_bar_counts_in_range

    counts = rth_bar_counts_in_range(MARKET_DB, LAST_1Y_FROM, LAST_1Y_TO)
    valid = [d for d in dates_inclusive(LAST_1Y_FROM, LAST_1Y_TO) if counts.get(d, 0) >= REPLAY_MIN_BARS]
    print(f"[Structural 1Y] Using {len(valid)} valid sessions ({LAST_1Y_FROM} → {LAST_1Y_TO}), source=local")
    report = run_structural_ablation_1y(valid)
    print_structural_ablation_table(report)
    REPORT_1Y_ABLATION_JSON.parent.mkdir(parents=True, exist_ok=True)
    slim = {k: v for k, v in report.items() if k != "trades_by_config"}
    REPORT_1Y_ABLATION_JSON.write_text(json.dumps(slim, indent=2, default=str), encoding="utf-8")
    write_structural_ablation_md(slim, REPORT_1Y_ABLATION_JSON)
    print(f"\nSaved: {REPORT_1Y_ABLATION_JSON}\nSaved: {REPORT_1Y_ABLATION_JSON.with_suffix('.md')}")
    return 0


def run_last_1y_report(*, try_dhan: bool = True) -> int:
    import json

    from analyst.ema8_prototype_spot_1y_8510 import (
        print_1y_tables,
        run_last_1y_baseline_replay,
        write_1y_report_md,
    )

    report = run_last_1y_baseline_replay(try_dhan=try_dhan)
    print_1y_tables(report)
    REPORT_1Y_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_1Y_JSON.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    write_1y_report_md(report, REPORT_1Y_JSON)
    print(f"\nSaved: {REPORT_1Y_JSON}\nSaved: {REPORT_1Y_JSON.with_suffix('.md')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="15m EMA8 prototype spot-only replay")
    parser.add_argument(
        "--source",
        choices=("auto", "local", "dhan"),
        default="auto",
        help="Candle source: local SQLite, force Dhan intraday, or auto",
    )
    parser.add_argument(
        "--no-dhan-compare",
        action="store_true",
        help="Skip Dhan OHLC cross-check when credentials are set",
    )
    parser.add_argument(
        "--ablation",
        action="store_true",
        help="Run Fixed-40 ablation (baseline vs improved vs BE lock)",
    )
    parser.add_argument(
        "--nov-2026",
        action="store_true",
        help=f"Use {len(NOV_2026_REGULAR_DAYS)} regular Nov 2026 sessions and save {REPORT_NOV_JSON.name}",
    )
    parser.add_argument(
        "--dates",
        nargs="+",
        default=None,
        help="Replay dates (space-separated; commas allowed inside tokens)",
    )
    parser.add_argument("--from-date", dest="from_date", default=None, help="Inclusive start YYYY-MM-DD")
    parser.add_argument("--to-date", dest="to_date", default=None, help="Inclusive end YYYY-MM-DD")
    parser.add_argument(
        "--audit-only",
        action="store_true",
        help="SQLite candle audit (+ Dhan backfill if token set); no replay",
    )
    parser.add_argument(
        "--last-1y",
        action="store_true",
        help="Sync + baseline spot replay for 2025-12-09..2026-12-08 (saves 1y JSON/MD)",
    )
    parser.add_argument(
        "--structural-ablation-1y",
        action="store_true",
        help="Run 6 structural filter configs across the synced 1y window (local SQLite)",
    )
    args = parser.parse_args()

    if args.nov_2026:
        days = NOV_2026_REGULAR_DAYS
    else:
        days = resolve_replay_days(args)

    try:
        if args.structural_ablation_1y:
            return run_structural_ablation_1y_report()

        if args.last_1y:
            try_dhan = args.source in ("auto", "dhan")
            return run_last_1y_report(try_dhan=try_dhan)

        if args.audit_only:
            pre = audit_and_backfill_sessions(days, try_dhan=args.source in ("auto", "dhan"))
            print_candle_audit_table(days, pre.get("per_day"), title="Candle audit / backfill")
            return 0

        if args.ablation:
            combined = None
            dec_days = tuple(REPLAY_DAYS_DEFAULT)
            save = None
            if args.nov_2026 or days == NOV_2026_REGULAR_DAYS:
                combined = tuple(dict.fromkeys([*NOV_2026_REGULAR_DAYS, *dec_days]))
                save = REPORT_NOV_JSON
            run_ablation(
                days,
                source=args.source,
                save_path=save,
                combined_days=combined,
                dec_compare_days=dec_days if combined else None,
                audit_preflight=bool(args.nov_2026),
            )
            return 0

        report = run_spot_replay(
            days=days,
            source=args.source,
            compare_dhan=not args.no_dhan_compare,
        )
        out_path = REPORT_NOV_JSON if args.nov_2026 else REPORT_JSON
        write_report(report, out_path)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())