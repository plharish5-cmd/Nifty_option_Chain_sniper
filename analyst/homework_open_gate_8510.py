"""Max-one open Homework lane position (1H 8-EMA + PA @ S/R)."""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional, Tuple


def is_homework_strategy(strategy_id: Any, signal: Optional[Dict[str, Any]] = None) -> bool:
    sid = str(strategy_id or "").upper()
    if sid.startswith("H1_8EMA") or sid.startswith("PA_SR"):
        return True
    sig = signal or {}
    if sig.get("pa_homework"):
        return True
    setup = str(sig.get("setup_name") or "")
    return "Homework" in setup or "PA @ S/R" in setup


def open_homework_position_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) FROM positions
        WHERE upper(status)='OPEN' AND (
            upper(coalesce(strategy_id,'')) LIKE 'H1_8EMA%'
            OR upper(coalesce(strategy_id,'')) LIKE 'PA_SR%'
            OR coalesce(strategy_setup,'') LIKE '%Homework%'
            OR coalesce(strategy_setup,'') LIKE '%PA @ S/R%'
        )
        """
    ).fetchone()
    return int(row[0] if row else 0)


def homework_entry_blocked(
    ledger_db: Any,
    strategy_id: Any,
    signal: Optional[Dict[str, Any]] = None,
    *,
    timeout_sec: float = 0.5,
) -> Tuple[bool, str]:
    """Return (blocked, reason) when another Homework position is already OPEN."""
    if not is_homework_strategy(strategy_id, signal):
        return False, ""
    try:
        with sqlite3.connect(str(ledger_db), timeout=float(timeout_sec)) as conn:
            n = open_homework_position_count(conn)
        if n > 0:
            return True, f"HOMEWORK_MAX_OPEN:{n}"
        return False, ""
    except sqlite3.Error:
        return False, ""