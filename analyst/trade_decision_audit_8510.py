"""Durable 15m prototype decision trace (SQLite) for UI CSV export."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

log = logging.getLogger("trade_decision_audit_8510")
IST = ZoneInfo("Asia/Kolkata")
_AUDIT_THROTTLE_SEC = 60.0


def _trade_audit_throttled(
    backend: Any,
    *,
    event_type: str,
    reason_code: str,
    detail: str,
    lane: str,
    context: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True when an identical row was logged recently (observability only)."""
    ctx = context or {}
    bar_key = ""
    try:
        from analyst.ema8_prototype_8510 import current_nse_15m_open_ts

        bar_key = str(current_nse_15m_open_ts(datetime.now(IST)))
    except Exception:
        bar_key = ""
    signature = "|".join(
        [
            str(lane),
            str(event_type),
            str(reason_code),
            str(ctx.get("direction") or ctx.get("armed") or ""),
            bar_key,
            str(detail or "")[:160],
        ]
    )
    store = backend.__dict__.setdefault("_trade_decision_audit_seen", {})
    now = time.monotonic()
    if now - float(store.get(signature, -1e20)) < _AUDIT_THROTTLE_SEC:
        return True
    store[signature] = now
    return False

SCHEMA = """
CREATE TABLE IF NOT EXISTS trade_decision_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    session_day TEXT NOT NULL,
    lane TEXT NOT NULL,
    event_type TEXT NOT NULL,
    reason_code TEXT,
    detail TEXT,
    context_json TEXT NOT NULL
)
"""


def ensure_trade_decision_audit(conn: sqlite3.Connection) -> None:
    conn.execute(SCHEMA)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(trade_decision_audit)")}
        if not cols:
            conn.execute(SCHEMA)
    except sqlite3.Error:
        conn.execute(SCHEMA)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_trade_decision_audit_day_id "
        "ON trade_decision_audit(session_day, id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_trade_decision_audit_lane_day_id "
        "ON trade_decision_audit(lane, session_day, id)"
    )


def record_trade_decision(
    backend: Any,
    *,
    event_type: str,
    reason_code: str = "",
    detail: str = "",
    lane: str = "prototype",
    context: Optional[Dict[str, Any]] = None,
    session_day: Optional[str] = None,
) -> bool:
    if _trade_audit_throttled(
        backend,
        event_type=event_type,
        reason_code=reason_code,
        detail=detail,
        lane=lane,
        context=context,
    ):
        return False
    try:
        at = datetime.now(IST)
        day = str(session_day or at.date().isoformat())
        from analyst.audit_settings_compact_8510 import compact_selected_settings
        from analyst.ledger_sqlite_8510 import begin_immediate_write, connect_ledger

        payload = dict(context or {})
        if isinstance(payload.get("selected_settings"), dict):
            compact_selected_settings(
                backend,
                payload,
                payload["selected_settings"],
                stage=str(event_type),
            )
        with connect_ledger(str(backend.ledger_db), timeout_sec=2.0, busy_timeout_ms=2000) as conn:
            begin_immediate_write(conn)
            ensure_trade_decision_audit(conn)
            conn.execute(
                """
                INSERT INTO trade_decision_audit
                    (recorded_at, session_day, lane, event_type, reason_code, detail, context_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    at.isoformat(),
                    day,
                    str(lane),
                    str(event_type),
                    str(reason_code or "")[:64],
                    str(detail or "")[:2000],
                    json.dumps(payload, default=str, allow_nan=False),
                ),
            )
            conn.commit()
        return True
    except Exception as exc:
        log.debug("trade_decision_audit write failed: %s", type(exc).__name__)
        return False


def record_from_intrabar_evaluation(
    backend: Any,
    st: Dict[str, Any],
    sigs: List[Dict[str, Any]],
    *,
    session_day: Optional[str] = None,
) -> None:
    st = st or {}
    extra = st.get("extra") if isinstance(st.get("extra"), dict) else {}
    reason = (
        st.get("block_reason")
        or st.get("phase")
        or st.get("state")
        or ""
    )
    code = _reason_code(str(reason), bool(sigs), st)
    record_trade_decision(
        backend,
        event_type="INTRABAR_EVAL",
        reason_code=code,
        detail=str(reason)[:2000] if reason else st.get("state", ""),
        context={
            "armed": st.get("armed"),
            "direction": st.get("direction"),
            "dynamic_e8": st.get("dynamic_e8"),
            "signals_n": len(sigs or []),
            "actions": st.get("actions"),
            "oi_extra_keys": list(extra.keys()) if isinstance(extra, dict) else [],
        },
        session_day=session_day,
    )
    if sigs:
        for sig in sigs:
            record_trade_decision(
                backend,
                event_type="TOUCH_ENTRY",
                reason_code="ENTRY_SIGNAL",
                detail=str(sig.get("setup_name") or sig.get("strategy_id") or "touch"),
                context={"signal": {k: sig.get(k) for k in ("strategy_id", "direction", "opt_side", "index_price")}},
                session_day=session_day,
            )
    flip = st.get("last_flip") or (extra or {}).get("last_flip")
    if flip:
        record_trade_decision(
            backend,
            event_type="ARM_FLIP",
            reason_code=str(flip),
            detail=str(st.get("phase") or ""),
            context={"direction": st.get("direction")},
            session_day=session_day,
        )


def _reason_code(reason: str, has_sigs: bool, st: Dict[str, Any]) -> str:
    if has_sigs:
        return "ENTRY_SIGNAL"
    ru = reason.upper()
    if "ALREADY OPEN" in ru or "POSITION ALREADY" in ru:
        return "SKIPPED:ACTIVE_POS"
    if "OUTSIDE_TOUCH" in ru or "RE-TOUCH" in ru and "WAITING" in ru:
        return "SKIPPED:OUTSIDE_TOUCH_TOL"
    if "QUOTE" in ru and "MISS" in ru:
        return "SKIPPED:QUOTE_MISSING"
    if "TOKEN" in ru or "DH-901" in ru or "807" in ru:
        return "SKIPPED:TOKEN_EXPIRED"
    if "CHOP" in ru:
        return "SKIPPED:CHOP_COOLDOWN"
    if "CUTOFF" in ru or "15:20" in reason or "NO ENTRY FROM" in ru:
        return "SKIPPED:CUTOFF"
    if st.get("armed"):
        return "ARMED_WAIT"
    return "STATE"


def read_trade_decisions(
    db: Any,
    day: Optional[str] = None,
    lane: Optional[str] = None,
    limit: int = 2000,
) -> List[Dict[str, Any]]:
    rows, _err = read_trade_decisions_with_status(db, day=day, lane=lane, limit=limit)
    return rows


def read_trade_decisions_with_status(
    db: Any,
    day: Optional[str] = None,
    lane: Optional[str] = None,
    limit: int = 2000,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    day = day or datetime.now(IST).date().isoformat()
    limit = max(1, min(int(limit), 10000))
    if not Path(db).is_file():
        return [], None
    try:
        from analyst.ledger_sqlite_8510 import connect_ledger

        with connect_ledger(str(db), read_only=True, timeout_sec=1.0, busy_timeout_ms=1000) as conn:
            conn.row_factory = sqlite3.Row
            where = "session_day=?"
            args: List[Any] = [day]
            if lane:
                where += " AND lane=?"
                args.append(lane)
            rows = conn.execute(
                f"SELECT * FROM trade_decision_audit WHERE {where} ORDER BY id DESC LIMIT ?",
                (*args, limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["context"] = json.loads(d.pop("context_json", "{}") or "{}")
            except json.JSONDecodeError:
                d["context"] = {}
            out.append(d)
        out.reverse()
        return out, None
    except sqlite3.Error as exc:
        log.warning("trade_decision_audit read failed: %s", exc)
        return [], str(exc)