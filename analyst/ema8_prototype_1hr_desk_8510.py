"""8510 desk wiring for 1HR 8 EMA Prototype — isolated state from 15m Prototype."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import datetime, time as dtime
from typing import Any, Dict, List, Optional

import pandas as pd

from analyst.ema8_prototype_1hr_8510 import (
    DEFAULT_CFG,
    current_nse_1h_open_ts,
    ensure_forming_b1h_bar,
    evaluate_ema8_prototype_1hr,
    evaluate_ema8_prototype_1hr_intrabar,
    load_ema8_prototype_1hr_cfg,
)
from analyst.nse_spot_candles_8510 import resample_nse_1h

log = logging.getLogger(__name__)
IST = __import__("zoneinfo").ZoneInfo("Asia/Kolkata")

STATE_TABLE = "ema8_prototype_1hr_state"
LOG_TABLE = "ema8_prototype_1hr_log"
STATUS_KEY = "ema8_prototype_1hr"
AUDIT_LANE = "prototype_1hr"
CFG_KEY = "ema8_prototype_1hr"


def ensure_sqlite_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            direction TEXT,
            cross_bar_open_ts INTEGER,
            cross_e8 REAL,
            consumed_cross_ts INTEGER,
            last_flip TEXT,
            away_seen INTEGER DEFAULT 0,
            last_traded_direction TEXT,
            sl_blocked_side TEXT,
            session_day TEXT,
            last_touch_ts REAL,
            last_exit_reason TEXT,
            open_position_id TEXT,
            updated_at TEXT
        );
        """
    )
    cur.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time TEXT NOT NULL,
            event TEXT NOT NULL,
            direction TEXT,
            dynamic_8ema REAL,
            spot REAL,
            reason TEXT,
            position_id TEXT
        );
        """
    )
    cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{LOG_TABLE}_id ON {LOG_TABLE}(id DESC);")


def _state(engine: Any) -> Dict[str, Any]:
    st = engine.__dict__.setdefault("_ema8_prototype_1hr_state", {})
    return st


def load_state(engine: Any) -> None:
    try:
        with sqlite3.connect(engine.ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(f"SELECT * FROM {STATE_TABLE} WHERE id=1").fetchone()
        if not row:
            return
        st = _state(engine)
        if row["direction"]:
            st["arm"] = {
                "direction": row["direction"],
                "cross_bar_open_ts": row["cross_bar_open_ts"],
                "cross_e8": row["cross_e8"],
                "away_seen": bool(row["away_seen"]),
            }
        if row["consumed_cross_ts"]:
            st["consumed_cross_ts"] = int(row["consumed_cross_ts"])
        for k in ("last_flip", "last_traded_direction", "sl_blocked_side", "last_exit_reason"):
            if row[k]:
                st[k] = str(row[k])
        if row["session_day"]:
            st["day"] = str(row["session_day"])
        if row["last_touch_ts"]:
            st["last_touch_ts"] = float(row["last_touch_ts"])
    except Exception as exc:
        log.warning("Could not load %s: %s", STATE_TABLE, exc)


def save_state(engine: Any) -> None:
    try:
        st = _state(engine)
        arm = st.get("arm") or {}
        from analyst.ledger_state_write_8510 import persist_ledger_write

        sl_blocked_side = st.get("sl_blocked_side")
        updated = datetime.now(IST).isoformat()
        row = (
            arm.get("direction"),
            arm.get("cross_bar_open_ts"),
            arm.get("cross_e8"),
            st.get("consumed_cross_ts"),
            st.get("last_flip"),
            1 if arm.get("away_seen") else 0,
            st.get("last_traded_direction"),
            sl_blocked_side,
            st.get("day"),
            st.get("last_touch_ts"),
            st.get("last_exit_reason"),
            (st.get("open") or {}).get("position_id"),
            updated,
        )

        def _write(conn: sqlite3.Connection) -> None:
            conn.execute(
                f"""
                INSERT OR REPLACE INTO {STATE_TABLE} (
                    id, direction, cross_bar_open_ts, cross_e8, consumed_cross_ts,
                    last_flip, away_seen, last_traded_direction, sl_blocked_side,
                    session_day, last_touch_ts, last_exit_reason, open_position_id, updated_at
                ) VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                row,
            )
            conn.execute(
                f"UPDATE {STATE_TABLE} SET sl_blocked_side=? WHERE id=1",
                (sl_blocked_side,),
            )

        persist_ledger_write(engine.ledger_db, _write)
    except Exception as exc:
        log.warning("Could not persist %s: %s", STATE_TABLE, exc)


def sync_open_position(engine: Any) -> None:
    try:
        from analyst.ema8_prototype_1hr_8510 import prototype_spot_is_long

        with sqlite3.connect(engine.ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM positions
                WHERE status IN ('OPEN', 'EXIT_FAILED')
                  AND upper(coalesce(strategy_id,'')) LIKE 'EMA8_PROTOTYPE_1HR%'
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        st = _state(engine)
        if row:
            p = dict(row)
            st["open"] = {
                "position_id": p.get("id"),
                "symbol": p.get("symbol"),
                "direction": "LONG" if prototype_spot_is_long(p) else "SHORT",
            }
        else:
            st.pop("open", None)
    except Exception as exc:
        log.debug("sync_open_position 1hr proto: %s", exc)


def log_event(
    engine: Any,
    *,
    event: str,
    direction: Any = None,
    dynamic_8ema: Any = None,
    spot: Any = None,
    reason: Any = None,
    position_id: Any = None,
) -> None:
    try:
        with sqlite3.connect(engine.ledger_db) as conn:
            conn.execute(
                f"""
                INSERT INTO {LOG_TABLE} (time, event, direction, dynamic_8ema, spot, reason, position_id)
                VALUES (?,?,?,?,?,?,?)
                """,
                (
                    datetime.now(IST).strftime("%H:%M:%S"),
                    str(event),
                    str(direction) if direction else None,
                    float(dynamic_8ema) if dynamic_8ema is not None else None,
                    float(spot) if spot is not None else None,
                    str(reason)[:500] if reason else None,
                    str(position_id) if position_id else None,
                ),
            )
            conn.commit()
    except Exception as exc:
        log.warning("Could not persist %s event: %s", LOG_TABLE, exc)


def get_log(engine: Any, limit: int = 50) -> List[Dict[str, Any]]:
    try:
        with sqlite3.connect(engine.ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT time, event, direction, dynamic_8ema, spot, reason, position_id
                FROM {LOG_TABLE}
                ORDER BY id DESC LIMIT ?
                """,
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


async def square_off_open(engine: Any, reason: str) -> None:
    try:
        with sqlite3.connect(engine.ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM positions
                WHERE status IN ('OPEN', 'EXIT_FAILED')
                  AND upper(coalesce(strategy_id,'')) LIKE 'EMA8_PROTOTYPE_1HR%'
                """
            ).fetchall()
        spot_idx = float((engine.cached_telemetry.get("spot") or {}).get("price") or 0.0)
        for r in rows:
            p = dict(r)
            await engine._close_position_with_broker(p, reason, spot_exit=spot_idx or None)
            log.info("[EMA8_PROTOTYPE_1HR] square-off %s — %s", p.get("symbol"), reason)
    except Exception as exc:
        log.warning("ema8 prototype 1hr square-off: %s", exc)


def handle_actions(engine: Any, actions: List[Dict[str, Any]]) -> None:
    for act in actions or []:
        atype = str(act.get("type")).upper()
        if atype == "SQUARE_OFF":
            reason = str(act.get("reason") or "OPPOSITE_8EMA_CLOSE")
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(square_off_open(engine, reason))
            except RuntimeError:
                asyncio.run(square_off_open(engine, reason))
            _state(engine).pop("open", None)
            save_state(engine)
        elif atype in ("ARM", "ARM_BLOCKED", "FLIP"):
            log_event(
                engine,
                event=atype.replace("_", " "),
                direction=act.get("direction"),
                dynamic_8ema=act.get("dynamic_8ema"),
                spot=act.get("spot"),
                reason=act.get("reason") or atype,
            )
            save_state(engine)
        elif atype == "RETOUCH_SEEN":
            _state(engine)["last_touch_ts"] = time.time()
            save_state(engine)
            seen = engine.__dict__.setdefault("_proto1hr_retouch_logged", {})
            key = str(act.get("direction"))
            if time.time() - float(seen.get(key, 0.0)) < 30.0:
                continue
            seen[key] = time.time()
            from analyst.ema8_display_audit_8510 import format_ema_touch_audit

            audit = getattr(engine, "_proto1hr_ema_audit", {}) or {}
            reason = format_ema_touch_audit(
                e8_live=float(act.get("dynamic_8ema") or audit.get("e8_live") or 0),
                spot=float(act.get("spot") or audit.get("spot") or 0),
                e8_closed=float(audit.get("e8_closed") or 0),
                at_hm=audit.get("at"),
            )
            log_event(
                engine,
                event="RETOUCH SEEN",
                direction=act.get("direction"),
                dynamic_8ema=act.get("dynamic_8ema"),
                spot=act.get("spot"),
                reason=reason,
            )
        elif atype == "CANCEL":
            log_event(engine, event="CANCELLED", direction=act.get("direction"), reason=act.get("reason"))


def refresh_ema_audit(engine: Any, b1h: pd.DataFrame, spot: float, **kw) -> None:
    try:
        from analyst.nse_spot_candles_8510 import ema4_ema8

        if b1h is None or b1h.empty or len(b1h) < 8:
            return
        e4, e8 = ema4_ema8(b1h["close"])
        e8_live = float(e8.iloc[-1])
        e8_closed = float(e8.iloc[-2]) if len(e8) >= 2 else None
        engine._proto1hr_ema_audit = {
            "e8_live": round(e8_live, 2),
            "e8_closed": round(e8_closed, 2) if e8_closed else None,
            "stale": False,
            "spot": round(float(spot), 2),
            "at": datetime.now(IST).strftime("%H:%M:%S"),
        }
        prev = dict(engine.strategy_status.get(STATUS_KEY) or {})
        prev["dynamic_e8"] = round(e8_live, 2)
        if e8_closed:
            prev["e8_closed"] = round(e8_closed, 2)
        engine.strategy_status[STATUS_KEY] = prev
    except Exception as exc:
        log.debug("proto1hr ema audit refresh: %s", exc)


def evaluate_on_closed_1h_bar(
    engine: Any,
    b60: pd.DataFrame,
    *,
    bar_ci: int,
    session_day: str,
    spot_price: float,
    signals: List[Dict[str, Any]],
) -> None:
    if getattr(engine, "_historical_eval", False):
        return
    cfg = load_ema8_prototype_1hr_cfg(engine.scanner_cfg)
    if not bool(cfg.get("enabled", False)):
        prev = dict(engine.strategy_status.get(STATUS_KEY) or {})
        prev.update(state="PAUSED", phase="DISABLED", block_reason="1HR Prototype PAUSED", enabled=False)
        engine.strategy_status[STATUS_KEY] = prev
        return
    sync_open_position(engine)
    live = float(spot_price or 0.0)
    if live <= 0:
        live = float((engine.cached_telemetry.get("spot") or {}).get("price") or 0.0)
    if live > 0:
        refresh_ema_audit(engine, b60, live)
    from analyst.proto_oi_filters_8510 import board_reads_from_board
    from analyst.oi_3m_gate_8510 import load_oi_3m_feature_cfg

    brd = board_reads_from_board(engine.desk8600_board())
    oi3_feat = load_oi_3m_feature_cfg(engine.scanner_cfg)
    oi3_read = engine._compute_oi_3m_read() if oi3_feat.get("enabled") else None
    proto_sigs, proto_st = evaluate_ema8_prototype_1hr(
        b60,
        bar_ci=bar_ci,
        cfg=cfg,
        proto_state=_state(engine),
        session_day=session_day,
        bb_gate_active=False,
        gate_meta=engine._gate_meta_for_signal,
        board_reads=brd,
        oi_3m_read=oi3_read,
        oi_3m_feature=oi3_feat,
    )
    from analyst.ema8_prototype_1hr_checklist import gate_signals_before_entry, checklist_summary_for_ui

    live = float(spot_price or 0.0)
    if live <= 0:
        live = float((engine.cached_telemetry.get("spot") or {}).get("price") or 0.0)
    proto_sigs, checklist_telem = gate_signals_before_entry(
        engine, proto_sigs, b60, live, cfg, _state(engine), board_reads=brd, b15=None
    )
    proto_st["trend_checklist"] = checklist_telem
    proto_st["trend_checklist_ui"] = checklist_summary_for_ui(checklist_telem)
    signals.extend(proto_sigs)
    prev = dict(engine.strategy_status.get(STATUS_KEY) or {})
    prev.update(proto_st)
    if getattr(engine, "exit_failure_banner", None):
        prev["block_reason"] = f"EXIT FAILED — {engine.exit_failure_banner.get('error')}"
    elif prev.get("last_exit_reason") == "OPPOSITE_8EMA_CLOSE":
        prev["block_reason"] = "Opposite Close — Exited"
    engine.strategy_status[STATUS_KEY] = prev
    try:
        from analyst.decision_audit_8510 import record_evaluation

        record_evaluation(engine, AUDIT_LANE, proto_st, proto_sigs)
    except Exception:
        pass
    handle_actions(engine, proto_st.get("actions"))
    save_state(engine)
    mem = engine.__dict__.setdefault("_ema8_prototype_1hr_log", [])
    for ps in proto_sigs:
        mem.insert(
            0,
            {
                "ts": datetime.now(IST).strftime("%H:%M:%S"),
                "strategy_id": ps.get("strategy_id"),
                "setup_name": ps.get("setup_name"),
                "direction": ps.get("direction"),
                "details": ps.get("details"),
            },
        )
    if len(mem) > 40:
        engine.__dict__["_ema8_prototype_1hr_log"] = mem[:40]


def sync_desk_status(engine: Any) -> None:
    from analyst.ema8_prototype_1hr_8510 import _execution_mode_labels, normalize_arm_mode
    from analyst.lane_live_routing_8510 import cockpit_route_tuple

    cfg = load_ema8_prototype_1hr_cfg(engine.scanner_cfg)
    _, exec_label = _execution_mode_labels(cfg)
    paper_only, live_cap, route_hint = cockpit_route_tuple(engine, "prototype_1hr")
    row = dict(engine.strategy_status.get(STATUS_KEY) or {})
    row["name"] = "1HR 8 EMA Prototype"
    row["execution_mode"] = exec_label
    row["paper_only_lane"] = paper_only
    row["live_trade_enabled"] = bool(cfg.get("live_trade_enabled", False))
    row["route_hint"] = route_hint
    row["live_trade_capable"] = live_cap
    row["enabled"] = bool(cfg.get("enabled", False))
    row["arm_mode"] = normalize_arm_mode(cfg)
    row["oi_filters"] = dict(cfg.get("oi_filters") or {})
    if not row["enabled"]:
        row["state"] = "PAUSED"
        row["phase"] = "DISABLED"
        row["block_reason"] = "1HR Prototype manually PAUSED"
    elif row.get("state") == "PAUSED":
        row["state"] = "SCANNING"
        row["phase"] = "WAITING FOR CLOSE"
        row["block_reason"] = ""
    try:
        from analyst.ema8_prototype_1hr_exit_8510 import (
            normalize_gtt_pct,
            normalize_sl_mode,
            proto1hr_risk_status_line,
        )

        row["sl_mode"] = normalize_sl_mode(cfg)
        row["gtt_target_pct"] = normalize_gtt_pct(cfg)
        row["desc"] = proto1hr_risk_status_line(cfg)
        row["risk_status_line"] = row["desc"]
    except Exception:
        row["desc"] = "1H Prototype — GTT / 100pt SL / C2C +4pt"
    engine.strategy_status[STATUS_KEY] = row


def cockpit_view(engine: Any) -> Dict[str, Any]:
    try:
        from analyst.cockpit_views_8510 import prototype_view
        from analyst.lane_live_routing_8510 import cockpit_route_tuple

        ep = dict(engine.strategy_status.get(STATUS_KEY) or {})
        paper, live_cap, route_hint = cockpit_route_tuple(engine, "prototype_1hr")
        ep["paper_only_lane"] = paper
        ep["route_hint"] = route_hint
        ep["live_trade_capable"] = live_cap
        route = "LIVE" if live_cap and str(getattr(engine, "execution_mode", "")) == "BOTH" else ""
        return prototype_view(
            ep,
            engine.__dict__.get("_ema8_prototype_1hr_state"),
            (engine.cached_telemetry.get("spot") or {}).get("price"),
            route,
            ema_audit=getattr(engine, "_proto1hr_ema_audit", None),
        )
    except Exception as exc:
        return {"step": 0, "headline": "status unavailable", "sub": type(exc).__name__, "steps": [], "route": ""}


def get_filter_config(engine: Any) -> Dict[str, Any]:
    from analyst.ema8_prototype_1hr_8510 import load_ema8_prototype_1hr_cfg, normalize_arm_mode

    c = load_ema8_prototype_1hr_cfg(engine.scanner_cfg)
    from analyst.ema8_prototype_1hr_exit_8510 import normalize_gtt_pct, normalize_sl_mode, proto1hr_risk_status_line

    out = {
        "ok": True,
        "enabled": bool(c.get("enabled", False)),
        "live_trade_enabled": bool(c.get("live_trade_enabled", False)),
        "execution_mode": c.get("execution_mode", "PAPER_ONLY"),
        "sl_mode": normalize_sl_mode(c),
        "gtt_target_pct": normalize_gtt_pct(c),
        "risk_status_line": proto1hr_risk_status_line(c),
        "arm_mode": normalize_arm_mode(c),
        "oi_filters": c.get("oi_filters") or {},
        "ribbon_filter_enabled": bool(c.get("ribbon_filter_enabled", False)),
        "ema_separation_enabled": bool(c.get("ema_separation_enabled", False)),
        "supertrend_enabled": bool(c.get("supertrend_enabled", False)),
        "retouch_requires_away": bool(c.get("retouch_requires_away", True)),
        "slow_market_exact_line": bool(c.get("slow_market_exact_line", False)),
        "reentry_same_side": bool(c.get("reentry_same_side", True)),
        "reentry_after_stop_loss": bool(c.get("reentry_after_stop_loss", False)),
        "e8_refresh_seconds": float(c.get("e8_refresh_seconds", 3.0) or 3.0),
        "checklist_enabled": bool(c.get("checklist_enabled", True)),
        "tier2_min_pass": int(c.get("tier2_min_pass", 3)),
        "target_mode": str(c.get("target_mode", "40")),
        "profit_lock_pts": float(c.get("profit_lock_pts", 40.0)),
        "target_pts": float(c.get("target_pts", 40.0)),
        "sl_pts": float(c.get("sl_pts", 100.0)),
        "last_entry_hhmm": str(c.get("last_entry_hhmm", "14:30")),
    }
    telem = getattr(engine, "_proto1hr_checklist", None) or (engine.strategy_status.get(STATUS_KEY) or {}).get("trend_checklist")
    if isinstance(telem, dict):
        from analyst.ema8_prototype_1hr_checklist import checklist_summary_for_ui

        out["trend_checklist"] = telem
        out["trend_checklist_ui"] = checklist_summary_for_ui(telem)
    try:
        from analyst.real_daily_stop_8510 import real_stop_telemetry

        out.update(real_stop_telemetry(engine, "ema8_prototype_1hr"))
    except Exception:
        pass
    return out


def update_filter_config(engine: Any, updates: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {
        "enabled",
        "execution_mode",
        "live_trade_enabled",
        "arm_mode",
        "oi_filters",
        "ribbon_filter_enabled",
        "ema_separation_enabled",
        "supertrend_enabled",
        "retouch_requires_away",
        "slow_market_exact_line",
        "reentry_same_side",
        "reentry_after_stop_loss",
        "e8_refresh_seconds",
        "touch_tol_pts",
        "touch_tol_slow_pts",
        "sl_mode",
        "gtt_target_pct",
        "real_profit_stop_enabled",
        "real_profit_stop_pts",
        "real_loss_stop_enabled",
        "real_loss_stop_pts",
        "reset_real_daily_stop",
        "checklist_enabled",
        "tier2_min_pass",
        "target_mode",
        "profit_lock_pts",
        "target_pts",
        "sl_pts",
        "last_entry_hhmm",
    }
    block = engine.scanner_cfg.setdefault(CFG_KEY, {})
    if not isinstance(block, dict):
        engine.scanner_cfg[CFG_KEY] = block = {}
    for k, v in (updates or {}).items():
        if k not in allowed:
            continue
        if k == "arm_mode":
            from analyst.ema8_prototype_1hr_8510 import normalize_arm_mode

            block[k] = normalize_arm_mode({**block, **{k: v}})
        elif k == "sl_mode":
            from analyst.ema8_prototype_1hr_exit_8510 import normalize_sl_mode

            block[k] = normalize_sl_mode({"sl_mode": v})
        elif k == "gtt_target_pct":
            from analyst.ema8_prototype_1hr_exit_8510 import normalize_gtt_pct

            block[k] = normalize_gtt_pct({**block, "gtt_target_pct": v})
        else:
            block[k] = v
    from analyst.real_daily_stop_8510 import apply_real_stop_updates

    apply_real_stop_updates(block, {k: v for k, v in (updates or {}).items() if k.startswith("real_") or k == "reset_real_daily_stop"})
    if "target_mode" in (updates or {}):
        tm = str(block.get("target_mode", "40")).upper()
        if tm == "30":
            block["target_pts"] = 30.0
        elif tm in ("40", ""):
            block["target_pts"] = 40.0
        elif tm == "WICK_SR_TRAIL":
            block["target_pts"] = float(block.get("target_pts", 40.0) or 40.0)
    if "sl_pts" not in block:
        block["sl_pts"] = float(block.get("sl_pts", 100.0) or 100.0)
    try:
        import json

        engine.cfg["scanner"] = engine.scanner_cfg
        with open(engine.config_path, "w", encoding="utf-8") as f:
            json.dump(engine.cfg, f, indent=2)
        log.info("[EMA8_PROTOTYPE_1HR] filter config persisted")
    except Exception as exc:
        log.warning("Could not persist %s config: %s", CFG_KEY, exc)
    sync_desk_status(engine)
    return get_filter_config(engine)


def _nse_1h_boundary_second(now: datetime) -> Optional[int]:
    """Seconds after a 1H NSE close when we should run prompt-boundary eval (1–4s)."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    else:
        now = now.astimezone(IST)
    open_new = datetime.fromtimestamp(current_nse_1h_open_ts(now), tz=IST)
    delta = (now - open_new).total_seconds()
    if 1.0 <= delta <= 4.0:
        return int(open_new.timestamp()) - 3600
    if now.hour == 15 and now.minute == 30 and 1.0 <= (now.second) <= 4.0:
        return int(datetime.combine(now.date(), dtime(15, 15), tzinfo=IST).timestamp())
    return None


def maybe_fast_evaluate_1h_close(engine: Any) -> bool:
    """Run closed-1H evaluation within 1–4s of boundary; returns True if ran."""
    now = datetime.now(IST)
    closed_open = _nse_1h_boundary_second(now)
    if closed_open is None:
        return False
    last = int(getattr(engine, "_last_live_eval_closed_1h_ts", 0) or 0)
    if closed_open <= last:
        return False
    df1 = engine._load_spot_1m_for_scanner()
    if df1.empty or len(df1) < 30:
        return False
    df1 = df1.copy()
    df1["dt"] = pd.to_datetime(df1["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    b60 = resample_nse_1h(df1.set_index("dt"))
    if len(b60) < 11:
        return False
    spot = float((engine.cached_telemetry.get("spot") or {}).get("price") or 0.0)
    sigs: List[Dict[str, Any]] = []
    evaluate_on_closed_1h_bar(
        engine,
        b60,
        bar_ci=-2,
        session_day=now.strftime("%Y-%m-%d"),
        spot_price=spot,
        signals=sigs,
    )
    if sigs:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(engine._process_strategy_signals(sigs))
        except RuntimeError:
            pass
    engine._last_live_eval_closed_1h_ts = closed_open
    return True


async def start_intrabar_worker(engine: Any) -> None:
    if getattr(engine, "_ema8_proto1hr_worker_started", False):
        return
    engine._ema8_proto1hr_worker_started = True
    log.info("1HR 8 EMA Prototype intrabar worker starting")
    while True:
        try:
            maybe_fast_evaluate_1h_close(engine)
            cfg = load_ema8_prototype_1hr_cfg(engine.scanner_cfg)
            refresh = max(1.0, min(float(cfg.get("e8_refresh_seconds", 3.0) or 3.0), 60.0))
            if not bool(cfg.get("enabled", False)):
                await asyncio.sleep(refresh)
                continue
            spot = float((engine.cached_telemetry.get("spot") or {}).get("price") or 0.0)
            if spot <= 0:
                await asyncio.sleep(refresh)
                continue
            from analyst.ema8_display_audit_8510 import spot_quote_stale

            stale, spot_age = spot_quote_stale(engine.cached_telemetry.get("spot"), max_age_sec=5.0)
            if stale:
                prev = dict(engine.strategy_status.get(STATUS_KEY) or {})
                prev["ema_stale"] = True
                prev["block_reason"] = f"EMA STALE — spot not updated ({spot_age:.0f}s)" if spot_age else "EMA STALE"
                engine.strategy_status[STATUS_KEY] = prev
                save_state(engine)
                await asyncio.sleep(refresh)
                continue
            df1 = await asyncio.to_thread(engine._load_spot_1m_for_scanner)
            if df1.empty or len(df1) < 30:
                await asyncio.sleep(refresh)
                continue
            df1 = df1.copy()
            df1["dt"] = pd.to_datetime(df1["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
            b60 = resample_nse_1h(df1.set_index("dt"))
            if b60.empty:
                await asyncio.sleep(refresh)
                continue
            bar_open_ts = current_nse_1h_open_ts(datetime.now(IST))
            b60, _ = ensure_forming_b1h_bar(b60, bar_open_ts=bar_open_ts, live_spot=spot)
            session_day = datetime.now(IST).strftime("%Y-%m-%d")
            form_high = form_low = tick_high = tick_low = spot
            try:
                bar_open = pd.Timestamp(bar_open_ts, unit="s", tz="Asia/Kolkata")
                forming = df1[df1["dt"] >= bar_open]
                if not forming.empty:
                    form_high = float(forming["high"].max())
                    form_low = float(forming["low"].min())
                last_tick_ts = getattr(engine, "_ema8_proto1hr_last_tick_ts", 0)
                cur_ts = int(time.time())
                if last_tick_ts > 0:
                    recent = df1[(df1["ts"] >= last_tick_ts) & (df1["ts"] <= cur_ts)]
                    if not recent.empty:
                        tick_high = max(float(recent["high"].max()), spot)
                        tick_low = min(float(recent["low"].min()), spot)
                engine._ema8_proto1hr_last_tick_ts = cur_ts
            except Exception as exc:
                log.debug("proto1hr forming ohlc: %s", exc)
            seen_hi, seen_lo = engine._take_tick_spot_range("ema8_proto1hr", spot)
            tick_high = max(float(tick_high), seen_hi)
            tick_low = min(float(tick_low), seen_lo)
            refresh_ema_audit(engine, b60, spot, form_high=form_high, form_low=form_low)
            if not _state(engine).get("arm"):
                await engine._sleep_tracking_spot("ema8_proto1hr", refresh)
                continue
            sync_open_position(engine)
            from analyst.proto_oi_filters_8510 import board_reads_from_board

            board = await asyncio.to_thread(engine.desk8600_board)
            board_reads = board_reads_from_board(board)
            from analyst.oi_3m_gate_8510 import load_oi_3m_feature_cfg

            oi3_feat = load_oi_3m_feature_cfg(engine.scanner_cfg)
            oi3_read = (
                await asyncio.to_thread(engine._compute_oi_3m_read)
                if oi3_feat.get("enabled")
                else None
            )
            from analyst.nse_spot_candles_8510 import resample_nse_15m

            b15 = resample_nse_15m(df1.set_index("dt")) if not df1.empty else None
            sigs, st = await asyncio.to_thread(
                evaluate_ema8_prototype_1hr_intrabar,
                b60,
                spot,
                cfg=cfg,
                proto_state=_state(engine),
                session_day=session_day,
                gate_meta=engine._gate_meta_for_signal,
                form_high=form_high,
                form_low=form_low,
                tick_high=tick_high,
                tick_low=tick_low,
                now_hm=datetime.now(IST).strftime("%H:%M"),
                board_reads=board_reads,
                oi_3m_read=oi3_read,
                oi_3m_feature=oi3_feat,
                desk8600_sources=board.get("sources"),
                scanner_cfg=engine.scanner_cfg,
            )
            from analyst.ema8_prototype_1hr_checklist import gate_signals_before_entry, checklist_summary_for_ui

            sigs, checklist_telem = gate_signals_before_entry(
                engine,
                sigs,
                b60,
                spot,
                cfg,
                _state(engine),
                board_reads=board_reads,
                b15=b15,
            )
            try:
                from analyst.desk8600_lane_gating_8510 import record_gating_audits

                track2 = (st.get("extra") or {}).get("desk8600_lane_gating")
                touched = bool(sigs) or any(
                    isinstance(a, dict) and a.get("type") == "RETOUCH_SEEN"
                    for a in (st.get("actions") or [])
                )
                if touched and isinstance(track2, dict):
                    arm = (_state(engine).get("arm") or {})
                    bull = str(arm.get("direction") or st.get("direction") or "").upper() == "LONG"
                    sid = "EMA8_PROTOTYPE_1HR_LONG" if bull else "EMA8_PROTOTYPE_1HR_SHORT"
                    record_gating_audits(engine, AUDIT_LANE, bull, track2, strategy_id=sid)
            except Exception:
                pass
            prev = dict(engine.strategy_status.get(STATUS_KEY) or {})
            prev.update(st)
            prev["ema_stale"] = False
            prev["trend_checklist"] = checklist_telem
            prev["trend_checklist_ui"] = checklist_summary_for_ui(checklist_telem)
            if sigs and checklist_telem and not checklist_telem.get("allowed"):
                prev["block_reason"] = "; ".join((checklist_telem.get("block_reasons") or [])[:3])
            engine.strategy_status[STATUS_KEY] = prev
            try:
                from analyst.decision_audit_8510 import record_evaluation

                record_evaluation(engine, AUDIT_LANE, st, sigs)
            except Exception:
                pass
            handle_actions(engine, st.get("actions"))
            save_state(engine)
            if sigs:
                await engine._process_strategy_signals(sigs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("1hr ema8 prototype intrabar worker: %s", exc)
        cfg = load_ema8_prototype_1hr_cfg(engine.scanner_cfg)
        refresh = max(1.0, min(float(cfg.get("e8_refresh_seconds", 3.0) or 3.0), 60.0))
        await engine._sleep_tracking_spot("ema8_proto1hr", refresh)


def ensure_allowlist_ids(engine: Any) -> None:
    if not bool(engine.algo_allowlist_cfg.get("enabled", False)):
        return
    raw = list(engine.algo_allowlist_cfg.get("strategy_ids") or [])
    upper = {str(x).strip().upper() for x in raw}
    for sid in ("EMA8_PROTOTYPE_1HR_LONG", "EMA8_PROTOTYPE_1HR_SHORT"):
        if sid not in upper:
            raw.append(sid)
            upper.add(sid)
    engine.algo_allowlist_cfg["strategy_ids"] = raw