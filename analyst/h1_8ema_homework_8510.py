"""H1 8-EMA Homework: stable trigger keys, consumed-bar tracking, live entry spot."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

from analyst.dhan_spot_rest_fallback_8510 import trusted_cached_nifty_spot
from analyst.homework_open_gate_8510 import ensure_homework_ledger_tables
from analyst.ledger_sqlite_8510 import connect_ledger

IST = ZoneInfo("Asia/Kolkata")

DEFAULT_ENTRY_SPOT_MAX_AGE_SEC = 25.0
DEFAULT_ENTRY_SPOT_MAX_DRIFT_PTS = 50.0


def homework_trigger_key(sig: Dict[str, Any]) -> str:
    """One execution per closed 15m eval slot + H1 bar + strategy id."""
    sid = str(sig.get("strategy_id") or "").upper()
    bar_15 = sig.get("asof_15m_open_ts") or sig.get("h1_homework_15m_open_ts")
    bar_1h = sig.get("h1_bar_open_ts") or sig.get("h1_homework_1h_open_ts")
    if bar_15 is not None and bar_1h is not None:
        return f"{sid}|15:{int(bar_15)}|1h:{int(bar_1h)}"
    if bar_15 is not None:
        return f"{sid}|15:{int(bar_15)}"
    return sid


def retry_queue_key(sig: Dict[str, Any]) -> str:
    sid = str(sig.get("strategy_id") or "").upper()
    if sid.startswith("H1_8EMA"):
        return homework_trigger_key(sig)
    return sid


def is_homework_trigger_consumed(ledger_db: Any, signal_key: str) -> bool:
    if not signal_key or not ledger_db:
        return False
    try:
        conn = connect_ledger(str(ledger_db), read_only=True)
        try:
            ensure_homework_ledger_tables(conn)
            row = conn.execute(
                "SELECT 1 FROM homework_consumed_signal WHERE signal_key=? LIMIT 1",
                (str(signal_key),),
            ).fetchone()
            return bool(row)
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def mark_homework_trigger_consumed(
    ledger_db: Any,
    signal_key: str,
    *,
    strategy_id: str = "",
    session_day: str = "",
) -> None:
    if not signal_key or not ledger_db:
        return
    day = session_day or datetime.now(IST).strftime("%Y-%m-%d")
    now_s = datetime.now(IST).isoformat()
    from analyst.ledger_state_write_8510 import persist_ledger_write

    def _write(conn: sqlite3.Connection) -> None:
        ensure_homework_ledger_tables(conn)
        conn.execute(
            """
            INSERT OR IGNORE INTO homework_consumed_signal
                (signal_key, session_day, strategy_id, consumed_at)
            VALUES (?,?,?,?)
            """,
            (str(signal_key), day, str(strategy_id or ""), now_s),
        )

    persist_ledger_write(str(ledger_db), _write)


def homework_entry_spot(
    backend: Any,
    sig: Dict[str, Any],
    *,
    max_age_sec: float = DEFAULT_ENTRY_SPOT_MAX_AGE_SEC,
) -> float:
    """Prefer fresh desk spot over the closed-bar index_price on the signal."""
    stale_fallback = float(sig.get("index_price") or 0.0)
    try:
        cfg = getattr(backend, "scanner_cfg", {}) or {}
        max_age = float(cfg.get("h1_homework_entry_spot_max_age_sec", max_age_sec) or max_age_sec)
    except (TypeError, ValueError):
        cfg = {}
        max_age = max_age_sec
    tele = getattr(backend, "cached_telemetry", None) or {}
    spot_blob = tele.get("spot") if isinstance(tele, dict) else None
    if isinstance(spot_blob, dict) and spot_blob.get("is_stale") is True:
        spot_blob = None
    try:
        max_drift = float(
            cfg.get("h1_homework_entry_spot_max_drift_pts", DEFAULT_ENTRY_SPOT_MAX_DRIFT_PTS)
            or DEFAULT_ENTRY_SPOT_MAX_DRIFT_PTS
        )
    except (TypeError, ValueError):
        max_drift = DEFAULT_ENTRY_SPOT_MAX_DRIFT_PTS

    def _reject_telemetry_outlier(telemetry_px: float) -> bool:
        if stale_fallback <= 0 or max_drift <= 0:
            return False
        drift = abs(float(telemetry_px) - stale_fallback)
        if drift > max_drift:
            log.warning(
                "homework entry spot: telemetry %.2f drifts %.1f pts from signal bar %.2f; using signal bar",
                telemetry_px,
                drift,
                stale_fallback,
            )
            return True
        return False

    px, _age = trusted_cached_nifty_spot(spot_blob, max_age_sec=max_age)
    if px and float(px) > 0 and not _reject_telemetry_outlier(float(px)):
        return float(px)
    try:
        cached = float((spot_blob or {}).get("price") or 0.0)
        if cached > 0 and _spot_blob_fresh(spot_blob, max_age) and not _reject_telemetry_outlier(cached):
            return cached
    except (TypeError, ValueError):
        pass
    return stale_fallback


def _spot_blob_fresh(spot_blob: Optional[Dict[str, Any]], max_age_sec: float) -> bool:
    if not isinstance(spot_blob, dict):
        return False
    try:
        import time as _time

        ue = float(spot_blob.get("updated_epoch") or 0.0)
        if ue <= 0:
            return False
        return (_time.time() - ue) <= float(max_age_sec)
    except (TypeError, ValueError):
        return False


def attach_h1_bar_metadata(
    sig_row: Dict[str, Any],
    *,
    asof_15m_open_ts: Optional[int],
    bar_ci: int,
    b15: Any,
    b60: Any,
) -> None:
    """Stamp closed-bar keys used for consume / retry de-duplication."""
    try:
        if asof_15m_open_ts is not None:
            sig_row["asof_15m_open_ts"] = int(asof_15m_open_ts)
        else:
            sig_row["asof_15m_open_ts"] = int(
                __import__("pandas").Timestamp(b15.index[bar_ci]).timestamp()
            )
    except Exception:
        pass
    try:
        sig_row["h1_bar_open_ts"] = int(
            __import__("pandas").Timestamp(b60.index[bar_ci]).timestamp()
        )
    except Exception:
        pass