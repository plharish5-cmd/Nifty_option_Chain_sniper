#!/usr/bin/env python3
"""Spot-only 15m 8 EMA Prototype replay (EMA8_PROTOTYPE) — no options required."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyst.ema8_prototype_8510 import (  # noqa: E402
    DEFAULT_CFG,
    append_cross_arm_actions,
    backtest_ema8_prototype_at_bar,
    bar_close_arm_triggers,
    load_ema8_prototype_cfg,
    note_prototype_exit,
    reentry_enabled,
)
from analyst import ema8_prototype_spot_replay_8510 as spot_rp
from analyst.ema8_prototype_spot_replay_8510 import (
    CONFIG_A,
    CONFIG_B,
    MARKET_DB,
    REPLAY_DAYS_DEFAULT,
    WARMUP_DAYS,
    ReplayConfig,
    exit_reason_label,
    instrument_retouch,
    load_spot_frames,
    scoreboard,
    simulate_spot_exit_for_proto,
)

REPLAY_DAYS = REPLAY_DAYS_DEFAULT
REPORT_JSON = ROOT / "data/replay_ema8_prototype_15m_dec03_08.json"


def ensure_session_candles(market_db: Path, session_day: str) -> Tuple[str, int]:
    """Return (data_source, bar_count) for session_day; optional Dhan backfill."""
    import sqlite3

    if not market_db.exists():
        market_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(market_db) as conn:
        n = conn.execute(
            """
            SELECT COUNT(*) FROM candles_1m
            WHERE sec_id='13'
              AND date(ts,'unixepoch','+330 minutes')=?
            """,
            (session_day,),
        ).fetchone()[0]
    if n and int(n) >= 200:
        return "local_sqlite_candles_1m_sec13", int(n)

    print(f"[DATA] Missing sparse local 1m for {session_day} ({n} rows) — trying Dhan intraday fallback…")
    try:
        from analyst.dhan_session_backfill_8510 import fetch_intraday_1m, upsert_spot_1m

        tok = os.environ.get("DHAN_ACCESS_TOKEN", "")
        cid = os.environ.get("DHAN_CLIENT_ID", "")
        base = os.environ.get("DHAN_BASE_URL", "https://api.dhan.co/v2")
        ok, rows, err = fetch_intraday_1m(
            base_url=base, access_token=tok, client_id=cid, session_day=session_day
        )
        if ok and rows:
            written = upsert_spot_1m(market_db, rows)
            return f"dhan_intraday_backfill ({written} bars)", written
        print(f"[DATA] Dhan fallback failed: {err}")
    except Exception as exc:
        print(f"[DATA] Dhan fallback error: {type(exc).__name__}: {exc}")
    if n:
        return "local_sqlite_partial", int(n)
    raise RuntimeError(f"No spot 1m data for {session_day}")


def replay_session_spot(
    session_day: str,
    bars: List[Dict[str, Any]],
    df_15m,
    day_to_1m: Dict[str, Any],
    scanner_cfg: Dict[str, Any],
    market_db: Path,
    proto_block: Dict[str, Any],
) -> List[Dict[str, Any]]:
    scanner_cfg = dict(scanner_cfg)
    scanner_cfg["ema8_prototype"] = proto_block
    cfg = load_ema8_prototype_cfg(scanner_cfg)
    eod_hm = str(proto_block.get("square_off_time") or "15:20")[:5]
    trades: List[Dict[str, Any]] = []
    proto_state: Dict[str, Any] = {"day": session_day}
    tgt_pts = float(proto_block.get("target_pts") or 40)
    sl_pts_cfg = float(proto_block.get("sl_pts") or 40)

    events: List[Dict[str, Any]] = []
    with instrument_retouch(events, session_day, cfg):
        for idx in range(20, len(bars) - 1):
            b = bars[idx]
            if str(b.get("day") or "") != session_day:
                continue
            hm = str(b.get("hm") or "")
            if hm < "09:15" or hm >= "15:30":
                continue
            spot_rp.CURRENT_BAR_HM = hm
            bar_open_ts = int(b.get("ts") or 0)
            if proto_state.get("bt_open"):
                if bar_open_ts >= int(proto_state["bt_open"].get("exit_ts") or 0):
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
            bull_cross, bear_cross = bar_close_arm_triggers(
                cfg,
                prev_c=float(b_prev["close"]),
                prev_e8=float(b_prev["e8"]),
                c=c,
                e8=e8,
                open_p=float(b.get("open") or c),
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

            for _sid, _sname, direc, tgt_pts, sl_pts, meta in signals:
                is_long = direc == "LONG"
                entry_spot = round(float(meta.get("entry_spot") or c), 2)
                entry_ts = int(meta.get("entry_ts") or bar_open_ts)
                e8_entry = round(float(meta.get("dynamic_e8_at_entry") or meta.get("e8") or e8), 2)
                entry_hm = str(meta.get("entry_hm") or hm)[:8]

                proto_res = simulate_spot_exit_for_proto(
                    proto_block,
                    bars=bars,
                    start_idx=idx,
                    entry_spot=entry_spot,
                    is_long=is_long,
                    sl_pts=float(sl_pts or sl_pts_cfg),
                    tgt_pts=float(tgt_pts),
                    eod_hm=eod_hm,
                    day_1m=day_to_1m.get(session_day),
                    entry_ts=entry_ts,
                )
                pnl = float(proto_res["st_pnl_pts"])
                trades.append(
                    {
                        "date": session_day,
                        "entry_time_ist": entry_hm[:8],
                        "side": "CE" if is_long else "PE",
                        "ema8_level": e8_entry,
                        "spot_entry": entry_spot,
                        "exit_time_ist": str(proto_res.get("exit_hm") or "")[:8],
                        "spot_exit": round(float(proto_res["exit_spot"]), 2),
                        "exit_reason": exit_reason_label(str(proto_res.get("exit_reason") or "")),
                        "spot_pts": round(pnl, 2),
                        "raw_exit_reason": proto_res.get("exit_reason"),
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
    trades.sort(key=lambda t: t.get("entry_time_ist") or "")
    return trades


def print_trade_rows(config_name: str, day: str, trades: List[Dict[str, Any]]) -> None:
    print(f"\n── {config_name} │ {day} │ Spot-only trades ──")
    hdr = (
        f"{'Date':<10} | {'Entry':^8} | {'Side':^4} | {'8EMA':>8} | {'Spot In':>9} | "
        f"{'Exit':^8} | {'Spot Out':>9} | {'Reason':^14} | {'Pts':>7}"
    )
    print(hdr)
    print("-" * len(hdr))
    for t in trades:
        print(
            f"{t['date']:<10} | {t['entry_time_ist']:^8} | {t['side']:^4} | "
            f"{t['ema8_level']:8.2f} | {t['spot_entry']:9.2f} | {t['exit_time_ist']:^8} | "
            f"{t['spot_exit']:9.2f} | {t['exit_reason']:^14} | {t['spot_pts']:+7.1f}"
        )
    sb = scoreboard(trades)
    print(
        f"  Day totals: Trades={sb['trades']} W/L={sb['wins']}/{sb['losses']} "
        f"Win%={sb['win_rate_pct']}% Σ={sb['total_spot_pts']:+.1f} "
        f"Avg={sb['avg_spot_pts']:+.1f} Best={sb['best_trade']:+.1f} "
        f"Worst={sb['worst_trade']:+.1f} MaxDD={sb['max_drawdown_pts']:.1f}"
    )


def run_spot_replay(
    days: Tuple[str, ...] = REPLAY_DAYS,
    market_db: Optional[Path] = None,
    configs: Tuple[ReplayConfig, ...] = (CONFIG_A, CONFIG_B),
) -> Dict[str, Any]:
    market_db = market_db or MARKET_DB
    scanner_cfg = {"ema8_prototype": CONFIG_A.to_proto_block()}
    report: Dict[str, Any] = {
        "mode": "spot_only",
        "strategy": "EMA8_PROTOTYPE_15m",
        "days": list(days),
        "market_db": str(market_db),
        "configs": {},
    }

    for rc in configs:
        cfg_report: Dict[str, Any] = {
            "label": rc.name,
            "settings": {
                "arm_mode": rc.arm_mode,
                "touch_tol_pts": rc.touch_tol_pts,
                "target_pts": rc.target_pts,
                "sl_pts": rc.sl_pts,
                "square_off_time": rc.square_off_time,
                "trailing_mode": rc.trailing_mode,
                "trail_after_target_enabled": rc.trail_after_target_enabled,
            },
            "per_day": {},
            "all_trades": [],
        }
        all_trades: List[Dict[str, Any]] = []
        print(f"\n{'='*72}\nCONFIG: {rc.name}\n{'='*72}")
        for day in days:
            src, _n = ensure_session_candles(market_db, day)
            print(f"[{day}] data_source={src}")
            _df1, df_15m, bars, day_to_1m = load_spot_frames(market_db, day, warmup_days=WARMUP_DAYS)
            proto_block = rc.to_proto_block()
            if str(proto_block.get("arm_mode")) != "any_close":
                raise RuntimeError(f"arm_mode must be any_close, got {proto_block.get('arm_mode')}")
            day_trades = replay_session_spot(
                day, bars, df_15m, day_to_1m, scanner_cfg, market_db, proto_block
            )
            for t in day_trades:
                t["data_source"] = src
            cfg_report["per_day"][day] = {
                "data_source": src,
                "trades": day_trades,
                "scoreboard": scoreboard(day_trades),
            }
            print_trade_rows(rc.name, day, day_trades)
            all_trades.extend(day_trades)
        cfg_report["all_trades"] = all_trades
        cfg_report["scoreboard_4day"] = scoreboard(all_trades)
        sb = cfg_report["scoreboard_4day"]
        print(
            f"\n▶ {rc.name} — 4-day aggregate: Trades={sb['trades']} "
            f"Win%={sb['win_rate_pct']}% Σ={sb['total_spot_pts']:+.1f} "
            f"Avg={sb['avg_spot_pts']:+.1f} MaxDD={sb['max_drawdown_pts']:.1f}"
        )
        report["configs"][rc.name] = cfg_report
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


def main() -> int:
    try:
        report = run_spot_replay()
        write_report(report)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())