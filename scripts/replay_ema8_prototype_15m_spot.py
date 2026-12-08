#!/usr/bin/env python3
"""Spot-only 15m 8 EMA Prototype replay (EMA8_PROTOTYPE) — no options required."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyst.ema8_prototype_spot_replay_8510 import (  # noqa: E402
    CONFIG_A,
    CONFIG_B,
    REPLAY_DAYS_DEFAULT,
    ReplayConfig,
    format_ts_ist,
    scoreboard,
)
from analyst.ema8_prototype_spot_replay_api_8510 import run_spot_replay_core  # noqa: E402

REPLAY_DAYS = REPLAY_DAYS_DEFAULT
REPORT_JSON = ROOT / "data/replay_ema8_prototype_15m_dec03_08.json"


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
    for day in days:
        audit = session_audits.get(day) or {}
        src = str(audit.get("replay_data_source") or "unknown")
        print_session_audit(day, src, audit)

    for rc in configs:
        print(f"\n{'='*72}\nCONFIG: {rc.name}\n{'='*72}")
        block = (report.get("configs") or {}).get(rc.name) or {}
        cum_all = 0.0
        trade_num = 0
        for day in days:
            day_block = (block.get("per_day") or {}).get(day) or {}
            src = str((session_audits.get(day) or {}).get("replay_data_source") or "unknown")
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


def write_report(report: Dict[str, Any], path: Path = REPORT_JSON) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md = path.with_suffix(".md")
    lines = [
        "# 8 EMA Prototype 15m Spot Replay (Dec 03–08 2026)",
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


def run_ablation(days: Tuple[str, ...] = REPLAY_DAYS, source: str = "local") -> int:
    from analyst.ema8_prototype_spot_replay_8510 import CONFIG_BASELINE, CONFIG_IMPROVED
    from analyst.ema8_prototype_spot_replay_api_8510 import run_spot_replay_core

    presets = [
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
    print("\n=== 1m MFE ablation (Fixed 40/40, sec_id=13) ===")
    for label, rc in presets:
        cfg = ReplayConfig(
            name=CONFIG_A.name,
            trailing_mode=CONFIG_A.trailing_mode,
            trail_after_target_enabled=CONFIG_A.trail_after_target_enabled,
            cutoff_enabled=rc.cutoff_enabled,
            cutoff_hhmm=rc.cutoff_hhmm,
            chop_box_cooldown_enabled=rc.chop_box_cooldown_enabled,
            chop_box_range_pts=rc.chop_box_range_pts,
            be_lock_trigger_pts=rc.be_lock_trigger_pts,
            be_lock_offset_pts=rc.be_lock_offset_pts,
        )
        rep = run_spot_replay_core(days, configs=(cfg,), source=source, compare_dhan=False)
        sb = (rep.get("configs") or {}).get(CONFIG_A.name, {}).get("scoreboard_4day") or {}
        print(
            f"{label}: Trades={sb.get('trades')} Win%={sb.get('win_rate_pct')}% "
            f"Net={sb.get('total_spot_pts'):+.2f} MaxDD={sb.get('max_drawdown_pts')}"
        )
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
        help="Run Dec 03–08 Fixed-40 ablation (baseline vs improved vs BE lock)",
    )
    args = parser.parse_args()
    try:
        if args.ablation:
            return run_ablation(source=args.source)
        report = run_spot_replay(
            source=args.source,
            compare_dhan=not args.no_dhan_compare,
        )
        write_report(report)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())