"""Off-hours entry guard and stray-position cleanup helpers (8510 desk)."""
from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from analyst.ema8_display_audit_8510 import spot_quote_stale
from analyst.ledger_sqlite_8510 import connect_ledger


def parse_contract_expiry_date(symbol: str) -> Optional[date]:
    """Expiry calendar date from a desk contract symbol, or None if unparseable."""
    if not symbol:
        return None
    try:
        head = str(symbol).split(" — ")[0].strip()
        if not head:
            return None
        return datetime.strptime(head, "%d %b %Y").date()
    except Exception:
        return None


def new_position_entry_allowed(
    *,
    market_open: bool,
    market_status: str,
    spot_blob: Optional[Dict[str, Any]],
    max_spot_age_sec: float = 5.0,
) -> Tuple[bool, str]:
    """Both market open and fresh spot are required before ANY new position."""
    if not market_open:
        return False, f"Market closed ({market_status}) — entries blocked (paper and live)"
    blob = spot_blob if isinstance(spot_blob, dict) else {}
    if blob.get("is_stale") is True:
        return False, "Spot feed STALE — entries blocked (fail closed)"
    stale, age = spot_quote_stale(blob, max_age_sec=max_spot_age_sec)
    if stale:
        age_s = f"{age:.1f}s" if age is not None else "unknown"
        return False, f"Spot feed STALE ({age_s}) — entries blocked (fail closed)"
    return True, ""


def resolve_position_cleanup_reason(
    *,
    symbol: str,
    now: datetime,
    market_open: bool,
    eod_square_off_time: dtime,
) -> Optional[str]:
    """Return close reason tag, or None if position should stay open."""
    today = now.date()
    exp = parse_contract_expiry_date(symbol)
    if exp is not None and exp < today:
        return "EXPIRED_CONTRACT_CLEANUP"
    t = now.time()
    if t >= eod_square_off_time:
        hh = eod_square_off_time.strftime("%H:%M")
        return f"EOD_SQUARE_OFF_{hh}"
    if not market_open:
        return "OFF_HOURS_CLEANUP"
    return None


_OPEN_STATUS = ("OPEN", "EXIT_PENDING", "EXIT_FAILED")


def fetch_open_positions_for_cleanup(
    ledger_db: Any,
    *,
    max_attempts: int = 4,
    retry_sleep_sec: float = 0.05,
) -> List[Dict[str, Any]]:
    """Lightweight open-position rows for cleanup (read-only + brief lock retry)."""
    path = Path(str(ledger_db))
    if not path.is_file():
        return []
    placeholders = ",".join("?" * len(_OPEN_STATUS))
    sql = (
        f"SELECT position_id, symbol, status, mode FROM positions "
        f"WHERE status IN ({placeholders})"
    )
    last_exc: Optional[Exception] = None
    for attempt in range(int(max_attempts)):
        try:
            conn = connect_ledger(str(path), read_only=True, timeout_sec=2.0, busy_timeout_ms=2500)
            try:
                rows = conn.execute(sql, _OPEN_STATUS).fetchall()
            finally:
                conn.close()
            return [
                {
                    "position_id": r[0],
                    "symbol": r[1],
                    "status": r[2],
                    "mode": r[3],
                }
                for r in rows
            ]
        except sqlite3.OperationalError as exc:
            last_exc = exc
            if "locked" not in str(exc).lower() or attempt >= max_attempts - 1:
                raise
            time.sleep(retry_sleep_sec * (attempt + 1))
    if last_exc:
        raise last_exc
    return []


def format_auto_close_log_line(
    *,
    symbol: str,
    mode: str,
    reason: str,
    at: datetime,
    ltp: float,
) -> str:
    mode_u = "PAPER" if "PAPER" in str(mode).upper() else "REAL"
    ts = at.strftime("%H:%M:%S")
    return f"AUTO-CLOSE {symbol} ({mode_u}) reason={reason} at {ts} IST, LTP {ltp:.2f}"