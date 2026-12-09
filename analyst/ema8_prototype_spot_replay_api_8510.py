"""15m EMA8 prototype spot-only replay engine + HTTP API payload builder."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from analyst import ema8_prototype_spot_replay_8510 as spot_rp
from analyst.ema8_prototype_8510 import (
    append_cross_arm_actions,
    backtest_ema8_prototype_at_bar,
    bar_close_arm_triggers,
    load_ema8_prototype_cfg,
    note_prototype_exit,
    reentry_enabled,
)
from analyst.ema8_prototype_risk_regime_8510 import (
    ChopBoxTracker,
    apply_proto_entry_risk_filters,
    read_risk_overlay,
)
from analyst.ema8_prototype_spot_replay_8510 import (
    CONFIG_A,
    CONFIG_B,
    MARKET_DB,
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

MODE_FIXED = "fixed_40"
MODE_TRAIL = "candle_trail"
MODE_BOTH = "both"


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

    if n_local >= 200:
        if compare_dhan and _dhan_creds()[0] and _dhan_creds()[1]:
            ok, rows, err = _fetch_dhan_session(session_day)
            if ok and rows:
                _maybe_compare_dhan(rows)
            else:
                audit["dhan_fetch_error"] = err
        return "local_sqlite_candles_1m_sec13", n_local, audit

    ok, rows, err = _fetch_dhan_session(session_day)
    if ok and rows:
        _maybe_compare_dhan(rows)
        from analyst.dhan_session_backfill_8510 import upsert_spot_1m

        written = upsert_spot_1m(market_db, rows)
        refreshed = session_ohlc_from_sqlite(market_db, session_day)
        audit["local_ohlc"] = refreshed
        return f"dhan_intraday_backfill ({written} bars)", int(refreshed.get("bar_count") or written), audit
    if n_local:
        return "local_sqlite_partial", n_local, audit
    raise RuntimeError(f"No spot 1m data for {session_day}")


def replay_session_spot(
    session_day: str,
    bars: List[Dict[str, Any]],
    df_15m,
    day_to_1m: Dict[str, Any],
    scanner_cfg: Dict[str, Any],
    market_db: Path,
    proto_block: Dict[str, Any],
    chop_tracker: Optional[ChopBoxTracker] = None,
    structural_spec: Optional[Any] = None,
    structural_ctx: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    scanner_cfg = dict(scanner_cfg)
    scanner_cfg["ema8_prototype"] = proto_block
    cfg = load_ema8_prototype_cfg(scanner_cfg)
    eod_hm = str(proto_block.get("square_off_time") or "15:20")[:5]
    trades: List[Dict[str, Any]] = []
    proto_state: Dict[str, Any] = {"day": session_day}
    sl_pts_cfg = float(proto_block.get("sl_pts") or 40)

    tracker = chop_tracker or ChopBoxTracker()
    tracker.on_session_day(session_day)
    overlay = read_risk_overlay(scanner_cfg)
    session_losses = 0
    from analyst.ema8_prototype_structural_ablation_8510 import structural_entry_allowed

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

            filtered, _skip = apply_proto_entry_risk_filters(
                signals,
                entry_hm=hm,
                current_e8=e8,
                session_day=session_day,
                tracker=tracker,
                scanner_cfg=scanner_cfg,
            )
            for _sid, _sname, direc, tgt_pts, sl_pts, meta in filtered:
                is_long = direc == "LONG"
                if structural_spec is not None and structural_ctx is not None:
                    if not structural_entry_allowed(
                        structural_spec,
                        is_long=is_long,
                        bar=b,
                        ctx=structural_ctx,
                        session_losses=session_losses,
                    ):
                        continue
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
                tracker.on_trade_closed(
                    pnl,
                    e8_entry,
                    enabled=bool(overlay.get("chop_box_cooldown_enabled", False)),
                    range_pts=float(overlay.get("chop_box_range_pts") or 15.0),
                )
                if structural_spec is not None and structural_spec.max_losses_per_day > 0 and pnl < 0:
                    session_losses += 1
    trades.sort(key=lambda t: t.get("entry_time_ist") or "")
    return trades


def run_spot_replay_core(
    days: Tuple[str, ...],
    market_db: Optional[Path] = None,
    configs: Tuple[ReplayConfig, ...] = (CONFIG_A, CONFIG_B),
    *,
    source: str = "auto",
    compare_dhan: bool = True,
    structural_body: Optional[Dict[str, Any]] = None,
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

    from analyst.ema8_prototype_live_structural_8510 import structural_spec_for_replay
    from analyst.ema8_prototype_structural_ablation_8510 import SessionStructuralContext

    structural_spec = structural_spec_for_replay(structural_body or {})

    session_audits: Dict[str, Any] = {}
    for day in days:
        src, _n, audit = ensure_session_candles(
            market_db, day, source=source, compare_dhan=compare_dhan
        )
        audit["replay_data_source"] = src
        session_audits[day] = audit
    report["session_audits"] = session_audits

    for rc in configs:
        cfg_report: Dict[str, Any] = {
            "label": rc.name,
            "per_day": {},
            "all_trades": [],
        }
        all_trades: List[Dict[str, Any]] = []
        chop_tracker = ChopBoxTracker()
        for day in days:
            day_audit = session_audits.get(day) or {}
            src = str(day_audit.get("replay_data_source") or "unknown")
            _df1, df_15m, bars, day_to_1m = load_spot_frames(market_db, day, warmup_days=WARMUP_DAYS)
            proto_block = rc.to_proto_block()
            structural_ctx = (
                SessionStructuralContext.build(market_db, day) if structural_spec else None
            )
            day_trades = replay_session_spot(
                day,
                bars,
                df_15m,
                day_to_1m,
                scanner_cfg,
                market_db,
                proto_block,
                chop_tracker=chop_tracker,
                structural_spec=structural_spec,
                structural_ctx=structural_ctx,
            )
            for t in day_trades:
                t["data_source"] = src
            cfg_report["per_day"][day] = {
                "data_source": src,
                "candle_audit": day_audit.get("local_ohlc"),
                "trades": day_trades,
                "scoreboard": scoreboard(day_trades),
            }
            all_trades.extend(day_trades)
        cfg_report["all_trades"] = all_trades
        cfg_report["scoreboard_4day"] = scoreboard(all_trades)
        report["configs"][rc.name] = cfg_report
    return report


def _summarize_trades(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    pts = [float(t.get("spot_pts") or 0) for t in trades]
    wins = sum(1 for p in pts if p > 0)
    losses = sum(1 for p in pts if p < 0)
    profit_pts = round(sum(p for p in pts if p > 0), 2)
    loss_pts = round(sum(abs(p) for p in pts if p < 0), 2)
    net = round(sum(pts), 2)
    pf = round(profit_pts / loss_pts, 3) if loss_pts > 0 else None
    n = len(pts)
    return {
        "total_trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "profit_pts": profit_pts,
        "loss_pts": loss_pts,
        "net_pts": net,
        "profit_factor": pf,
    }


def _daily_summary(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    pts = [float(t.get("spot_pts") or 0) for t in trades]
    wins = sum(1 for p in pts if p > 0)
    losses = sum(1 for p in pts if p < 0)
    return {
        "Trades": len(trades),
        "W/L": f"{wins}/{losses}",
        "wins": wins,
        "losses": losses,
        "Profit_Pts": round(sum(p for p in pts if p > 0), 2),
        "Loss_Pts": round(sum(abs(p) for p in pts if p < 0), 2),
        "Net_Aggregate_Pts": round(sum(pts), 2),
    }


def _candle_audit_block(session_audits: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for day, audit in (session_audits or {}).items():
        loc = audit.get("local_ohlc") or {}
        out[day] = {
            "data_source": audit.get("replay_data_source"),
            "bar_count": loc.get("bar_count"),
            "first_ist": format_ts_ist(loc.get("ts_first")),
            "last_ist": format_ts_ist(loc.get("ts_last")),
            "open": loc.get("open"),
            "high": loc.get("high"),
            "low": loc.get("low"),
            "close": loc.get("close"),
        }
    return out


def _api_trades_list(trades: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    cum = 0.0
    for idx, t in enumerate(trades, 1):
        pnl = float(t.get("spot_pts") or 0)
        cum = round(cum + pnl, 2)
        rows.append(
            {
                "idx": idx,
                "date": t.get("date"),
                "side": t.get("side"),
                "entry_ist": t.get("entry_time_ist"),
                "ema8": t.get("ema8_level"),
                "entry_spot": t.get("spot_entry"),
                "exit_ist": t.get("exit_time_ist"),
                "exit_spot": t.get("spot_exit"),
                "pnl_pts": pnl,
                "cum_pts": cum,
                "reason": t.get("exit_reason"),
            }
        )
    return rows


def _config_key_for_rc(rc: ReplayConfig) -> str:
    if rc.name == CONFIG_A.name:
        return MODE_FIXED
    return MODE_TRAIL


def _payload_for_config(
    report: Dict[str, Any], rc: ReplayConfig
) -> Dict[str, Any]:
    block = (report.get("configs") or {}).get(rc.name) or {}
    all_trades = list(block.get("all_trades") or [])
    daily: Dict[str, Any] = {}
    for day, day_block in (block.get("per_day") or {}).items():
        daily[day] = _daily_summary(list(day_block.get("trades") or []))
    return {
        "config_label": rc.name,
        "daily_summary": daily,
        "aggregate": _summarize_trades(all_trades),
        "trades": _api_trades_list(all_trades),
    }


def normalize_spot_replay_request(body: Dict[str, Any]) -> Tuple[List[str], str, str]:
    dates = body.get("dates") or []
    if isinstance(dates, str):
        dates = [d.strip() for d in dates.split(",") if d.strip()]
    mode = str(body.get("mode") or MODE_FIXED)
    source = str(body.get("source") or "auto")
    return list(dates), mode, source


def execute_ema8_prototype_spot_replay_api(
    *,
    dates: List[str],
    mode: str = MODE_FIXED,
    source: str = "auto",
    market_db: Optional[Path] = None,
    compare_dhan: bool = True,
    risk_body: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not dates:
        raise ValueError("dates required")
    days = tuple(str(d).strip() for d in dates if str(d).strip())
    mode = str(mode or MODE_FIXED).lower().replace("-", "_")
    source = str(source or "auto").lower()
    compare_dhan = compare_dhan and source != "local"

    configs: Tuple[ReplayConfig, ...]
    if mode == MODE_BOTH:
        configs = (CONFIG_A, CONFIG_B)
    elif mode in (MODE_TRAIL, "ema_candle_trail"):
        configs = (CONFIG_B,)
    else:
        configs = (CONFIG_A,)
        mode = MODE_FIXED

    configs = _apply_risk_overlay_to_configs(configs, risk_body or {})
    report = run_spot_replay_core(
        days,
        market_db=market_db,
        configs=configs,
        source=source,
        compare_dhan=compare_dhan,
        structural_body=risk_body or {},
    )
    candle_audit = _candle_audit_block(report.get("session_audits") or {})

    if mode == MODE_BOTH:
        return {
            "ok": True,
            "mode": MODE_BOTH,
            "dates": list(days),
            "source": source,
            "candle_audit": candle_audit,
            "variants": {
                MODE_FIXED: _payload_for_config(report, CONFIG_A),
                MODE_TRAIL: _payload_for_config(report, CONFIG_B),
            },
        }

    rc = configs[0]
    payload = _payload_for_config(report, rc)
    return {
        "ok": True,
        "mode": mode,
        "dates": list(days),
        "source": source,
        "candle_audit": candle_audit,
        "daily_summary": payload["daily_summary"],
        "aggregate": payload["aggregate"],
        "trades": payload["trades"],
    }


def _apply_risk_overlay_to_configs(
    configs: Tuple[ReplayConfig, ...],
    body: Dict[str, Any],
) -> Tuple[ReplayConfig, ...]:
    risk_keys = (
        "cutoff_enabled",
        "cutoff_hhmm",
        "chop_box_cooldown_enabled",
        "chop_box_range_pts",
        "be_lock_trigger_pts",
        "be_lock_offset_pts",
    )
    overrides = {k: body[k] for k in risk_keys if k in (body or {})}
    if not overrides:
        return configs
    out: List[ReplayConfig] = []
    for rc in configs:
        merged = ReplayConfig(
            name=rc.name,
            arm_mode=rc.arm_mode,
            touch_tol_pts=rc.touch_tol_pts,
            target_pts=rc.target_pts,
            sl_pts=rc.sl_pts,
            square_off_time=rc.square_off_time,
            trailing_mode=rc.trailing_mode,
            trail_after_target_enabled=rc.trail_after_target_enabled,
            cutoff_enabled=overrides.get("cutoff_enabled", rc.cutoff_enabled),
            cutoff_hhmm=str(overrides.get("cutoff_hhmm", rc.cutoff_hhmm)),
            chop_box_cooldown_enabled=overrides.get(
                "chop_box_cooldown_enabled", rc.chop_box_cooldown_enabled
            ),
            chop_box_range_pts=float(overrides.get("chop_box_range_pts", rc.chop_box_range_pts)),
            be_lock_trigger_pts=float(overrides.get("be_lock_trigger_pts", rc.be_lock_trigger_pts)),
            be_lock_offset_pts=float(overrides.get("be_lock_offset_pts", rc.be_lock_offset_pts)),
        )
        out.append(merged)
    return tuple(out)


def run_ema8_prototype_spot_replay_request(body: Dict[str, Any]) -> Dict[str, Any]:
    """HTTP POST body handler for /api/replay/ema8_prototype_spot."""
    dates, mode, source = normalize_spot_replay_request(body or {})
    compare = source != "local"
    preset = str((body or {}).get("risk_preset") or "").lower()
    if preset == "baseline":
        body = {
            **(body or {}),
            "cutoff_enabled": False,
            "cutoff_hhmm": "",
            "chop_box_cooldown_enabled": False,
            "be_lock_trigger_pts": 0.0,
        }
    elif preset in ("improved", "default_improved"):
        body = {
            **(body or {}),
            "cutoff_enabled": True,
            "cutoff_hhmm": "14:30",
            "chop_box_cooldown_enabled": True,
            "be_lock_trigger_pts": 0.0,
        }
    elif preset == "be25":
        body = {
            **(body or {}),
            "cutoff_enabled": True,
            "chop_box_cooldown_enabled": True,
            "be_lock_trigger_pts": 25.0,
        }
    elif preset == "be30":
        body = {
            **(body or {}),
            "cutoff_enabled": True,
            "chop_box_cooldown_enabled": True,
            "be_lock_trigger_pts": 30.0,
        }
    return execute_ema8_prototype_spot_replay_api(
        dates=dates,
        mode=mode,
        source=source,
        compare_dhan=compare,
        risk_body=body,
    )