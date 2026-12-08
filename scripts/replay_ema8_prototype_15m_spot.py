#!/usr/bin/env python3
"""Spot-only 15m 8 EMA Prototype replay (EMA8_PROTOTYPE) — no options required."""
from __future__ import annotations

import argparse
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
    compare_ohlc,
    exit_reason_label,
    format_ts_ist,
    instrument_retouch,
    load_spot_frames,
    scoreboard,
    session_ohlc_from_dhan_rows,
    session_ohlc_from_sqlite,
    simulate_spot_exit_for_proto,
)

REPLAY_DAYS = REPLAY_DAYS_DEFAULT
REPORT_JSON = ROOT / "data/replay_ema8_prototype_15m_dec03_08.json"


def _dhan_creds() -> Tuple[str, str, str]:
    return (
        os.environ.get("DHAN_ACCESS_TOKEN", ""),
        os.environ.get("DHAN_CLIENT_ID", ""),
        os.environ.get("DHAN_BASE_URL", "https://api.dhan.co/v2"),
    )


def _fetch_dhan_session(session_day: str) -> Tuple[bool, List[Dict[str, Any]], str]:
    from analyst.dhan_session_backfill_8510 import fetch_intraday_1m

    tok, cid, base = _dhan_creds()
    return fetch_intraday_1m(
        base_url=base,
        access_token=tok,
        client_id=cid,
        session_day=session_day,
        sec_id="13",
        segment="IDX_I",
        instrument="INDEX",
    )


def ensure_session_candles(
    market_db: Path,
    session_day: str,
    *,
    source: str = "auto",
    compare_dhan: bool = True,
) -> Tuple[str, int, Dict[str, Any]]:
    """Return (data_source_label, bar_count, audit_block) for session_day."""
    import sqlite3

    if not market_db.exists():
        market_db.parent.mkdir(parents=True, exist_ok=True)

    local_ohlc: Dict[str, Any] = {}
    if market_db.exists():
        try:
            local_ohlc = session_ohlc_from_sqlite(market_db, session_day)
        except Exception:
            local_ohlc = {"bar_count": 0}

    audit: Dict[str, Any] = {
        "session_day": session_day,
        "sqlite_path": str(market_db),
        "sec_id": "13",
        "segment": "IDX_I",
        "instrument": "INDEX",
        "local_ohlc": local_ohlc,
        "dhan_ohlc": None,
        "ohlc_delta": None,
    }
    n_local = int(local_ohlc.get("bar_count") or 0)

    def _maybe_compare_dhan(rows: List[Dict[str, Any]]) -> None:
        if not compare_dhan or not rows:
            return
        dhan_ohlc = session_ohlc_from_dhan_rows(rows)
        audit["dhan_ohlc"] = dhan_ohlc
        audit["ohlc_delta"] = compare_ohlc(local_ohlc, dhan_ohlc)

    source = str(source or "auto").lower()
    if source == "dhan":
        print(f"[DATA] --source dhan: POST /v2/charts/intraday securityId=13 IDX_I INDEX for {session_day}")
        ok, rows, err = _fetch_dhan_session(session_day)
        if not ok or not rows:
            raise RuntimeError(f"Dhan intraday fetch failed for {session_day}: {err}")
        _maybe_compare_dhan(rows)
        from analyst.dhan_session_backfill_8510 import upsert_spot_1m

        written = upsert_spot_1m(market_db, rows)
        refreshed = session_ohlc_from_sqlite(market_db, session_day)
        audit["local_ohlc"] = refreshed
        label = f"dhanhq_post_charts_intraday_sec13 (upserted {written} bars)"
        return label, int(refreshed.get("bar_count") or written), audit

    if source == "local":
        if n_local < 50:
            raise RuntimeError(f"Insufficient local 1m for {session_day} ({n_local} bars)")
        if compare_dhan and _dhan_creds()[0] and _dhan_creds()[1]:
            ok, rows, err = _fetch_dhan_session(session_day)
            if ok and rows:
                _maybe_compare_dhan(rows)
            else:
                audit["dhan_fetch_error"] = err
        return "local_sqlite_candles_1m_sec13", n_local, audit

    # auto: use local when dense; else Dhan backfill
    if n_local >= 200:
        if compare_dhan and _dhan_creds()[0] and _dhan_creds()[1]:
            ok, rows, err = _fetch_dhan_session(session_day)
            if ok and rows:
                _maybe_compare_dhan(rows)
            else:
                audit["dhan_fetch_error"] = err
        return "local_sqlite_candles_1m_sec13", n_local, audit

    print(f"[DATA] Missing sparse local 1m for {session_day} ({n_local} rows) — trying Dhan intraday fallback…")
    ok, rows, err = _fetch_dhan_session(session_day)
    if ok and rows:
        _maybe_compare_dhan(rows)
        from analyst.dhan_session_backfill_8510 import upsert_spot_1m

        written = upsert_spot_1m(market_db, rows)
        refreshed = session_ohlc_from_sqlite(market_db, session_day)
        audit["local_ohlc"] = refreshed
        return f"dhan_intraday_backfill ({written} bars)", int(refreshed.get("bar_count") or written), audit
    print(f"[DATA] Dhan fallback failed: {err}")
    if n_local:
        return "local_sqlite_partial", n_local, audit
    raise RuntimeError(f"No spot 1m data for {session_day}")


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
    market_db: Optional[Path] = None,
    configs: Tuple[ReplayConfig, ...] = (CONFIG_A, CONFIG_B),
    *,
    source: str = "auto",
    compare_dhan: bool = True,
) -> Dict[str, Any]:
    market_db = market_db or MARKET_DB
    scanner_cfg = {"ema8_prototype": CONFIG_A.to_proto_block()}
    report: Dict[str, Any] = {
        "mode": "spot_only",
        "strategy": "EMA8_PROTOTYPE_15m",
        "days": list(days),
        "market_db": str(market_db),
        "data_source_mode": source,
        "session_audits": {},
        "configs": {},
    }

    session_audits: Dict[str, Any] = {}
    for day in days:
        src, _n, audit = ensure_session_candles(
            market_db, day, source=source, compare_dhan=compare_dhan
        )
        audit["replay_data_source"] = src
        session_audits[day] = audit
        print_session_audit(day, src, audit)
    report["session_audits"] = session_audits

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
        cum_all = 0.0
        trade_num = 0
        for day in days:
            day_audit = session_audits.get(day) or {}
            src = str(day_audit.get("replay_data_source") or "unknown")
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
                "candle_audit": day_audit.get("local_ohlc"),
                "trades": day_trades,
                "scoreboard": scoreboard(day_trades),
            }
            cum_all = print_trade_rows(
                rc.name, day, day_trades, row_offset=trade_num, cum_start=cum_all
            )
            trade_num += len(day_trades)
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
    args = parser.parse_args()
    try:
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