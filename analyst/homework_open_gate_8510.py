"""Max-one open Homework lane position (1H 8-EMA + PA @ S/R)."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

from analyst.ledger_sqlite_8510 import connect_ledger
from analyst.ledger_sqlite_8510 import ledger_immediate_transaction

IST = ZoneInfo("Asia/Kolkata")

HOMEWORK_SCHEMA = """
CREATE TABLE IF NOT EXISTS homework_consumed_signal (
    signal_key TEXT PRIMARY KEY,
    session_day TEXT,
    strategy_id TEXT,
    consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS homework_entry_lease (
    lease_id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    signal_key TEXT,
    acquired_at TEXT NOT NULL,
    released_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_homework_entry_lease_active ON homework_entry_lease(released_at);
"""

_IN_FLIGHT_STATUSES = ("OPEN", "EXIT_PENDING", "EXIT_FAILED")
_DEFAULT_LEASE_MAX_AGE_SEC = 180.0


def ensure_homework_ledger_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(HOMEWORK_SCHEMA)


def is_homework_strategy(strategy_id: Any, signal: Optional[Dict[str, Any]] = None) -> bool:
    sid = str(strategy_id or "").upper()
    if sid.startswith("H1_8EMA") or sid.startswith("PA_SR"):
        return True
    sig = signal or {}
    if sig.get("pa_homework"):
        return True
    setup = str(sig.get("setup_name") or "")
    return "Homework" in setup or "PA @ S/R" in setup


def _homework_position_filter_sql() -> str:
    return """
        upper(coalesce(status,'')) IN ('OPEN','EXIT_PENDING','EXIT_FAILED')
        AND (
            upper(coalesce(strategy_id,'')) LIKE 'H1_8EMA%'
            OR upper(coalesce(strategy_id,'')) LIKE 'PA_SR%'
            OR coalesce(strategy_setup,'') LIKE '%Homework%'
            OR coalesce(strategy_setup,'') LIKE '%PA @ S/R%'
        )
    """


def open_homework_position_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) FROM positions WHERE {_homework_position_filter_sql()}"
    ).fetchone()
    return int(row[0] if row else 0)


def _active_homework_lease_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM homework_entry_lease WHERE released_at IS NULL"
    ).fetchone()
    return int(row[0] if row else 0)


def _purge_stale_leases(conn: sqlite3.Connection, *, max_age_sec: float = _DEFAULT_LEASE_MAX_AGE_SEC) -> None:
    if max_age_sec <= 0:
        return
    cutoff = datetime.now(IST).timestamp() - float(max_age_sec)
    rows = conn.execute(
        "SELECT lease_id, acquired_at FROM homework_entry_lease WHERE released_at IS NULL"
    ).fetchall()
    for lease_id, acquired_at in rows:
        try:
            ts = datetime.fromisoformat(str(acquired_at)).timestamp()
        except (TypeError, ValueError):
            ts = 0.0
        if ts and ts < cutoff:
            conn.execute(
                "UPDATE homework_entry_lease SET released_at=? WHERE lease_id=?",
                (datetime.now(IST).isoformat(), int(lease_id)),
            )


def _ledger_homework_check(ledger_db: Any) -> Tuple[bool, str, int]:
    """Return (blocked, reason, in_flight_total)."""
    conn = connect_ledger(str(ledger_db))
    try:
        ensure_homework_ledger_tables(conn)
        with ledger_immediate_transaction(conn):
            _purge_stale_leases(conn)
            n_pos = open_homework_position_count(conn)
            n_lease = _active_homework_lease_count(conn)
            total = n_pos + n_lease
            if total > 0:
                return True, f"HOMEWORK_MAX_OPEN:{total}", total
            return False, "", total
    finally:
        conn.close()


def homework_entry_blocked(
    ledger_db: Any,
    strategy_id: Any,
    signal: Optional[Dict[str, Any]] = None,
    *,
    timeout_sec: float = 5.0,
    retries: int = 3,
) -> Tuple[bool, str]:
    """Return (blocked, reason) when another Homework position is in flight."""
    if not is_homework_strategy(strategy_id, signal):
        return False, ""
    del timeout_sec  # connect_ledger uses busy_timeout pragmas
    last_exc: Optional[BaseException] = None
    for attempt in range(max(1, int(retries))):
        try:
            blocked, why, _ = _ledger_homework_check(ledger_db)
            return blocked, why
        except sqlite3.OperationalError as exc:
            last_exc = exc
            if "locked" not in str(exc).lower() or attempt >= retries - 1:
                break
            time.sleep(0.05 * (attempt + 1))
        except sqlite3.Error as exc:
            last_exc = exc
            break
    return True, f"HOMEWORK_GATE_UNAVAILABLE:{type(last_exc).__name__ if last_exc else 'Error'}"


def try_acquire_homework_entry_slot(
    ledger_db: Any,
    strategy_id: Any,
    signal: Optional[Dict[str, Any]] = None,
    *,
    signal_key: str = "",
    retries: int = 3,
) -> Tuple[bool, Any]:
    """Atomic check + short-lived lease immediately before order submission."""
    if not is_homework_strategy(strategy_id, signal):
        return True, None
    sig = signal or {}
    sk = str(signal_key or sig.get("homework_signal_key") or "")
    sid = str(strategy_id or sig.get("strategy_id") or "")
    last_exc: Optional[BaseException] = None
    for attempt in range(max(1, int(retries))):
        conn = connect_ledger(str(ledger_db))
        try:
            ensure_homework_ledger_tables(conn)
            with ledger_immediate_transaction(conn):
                _purge_stale_leases(conn)
                n_pos = open_homework_position_count(conn)
                n_lease = _active_homework_lease_count(conn)
                total = n_pos + n_lease
                if total > 0:
                    return False, f"HOMEWORK_MAX_OPEN:{total}"
                cur = conn.execute(
                    """
                    INSERT INTO homework_entry_lease (strategy_id, signal_key, acquired_at)
                    VALUES (?,?,?)
                    """,
                    (sid, sk, datetime.now(IST).isoformat()),
                )
                lease_id = int(cur.lastrowid or 0)
            return True, lease_id
        except sqlite3.OperationalError as exc:
            last_exc = exc
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if "locked" not in str(exc).lower() or attempt >= retries - 1:
                break
            time.sleep(0.05 * (attempt + 1))
        except sqlite3.Error as exc:
            last_exc = exc
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            break
        finally:
            conn.close()
    return False, f"HOMEWORK_GATE_UNAVAILABLE:{type(last_exc).__name__ if last_exc else 'Error'}"


def release_homework_entry_lease(ledger_db: Any, lease_id: Any) -> None:
    if not ledger_db or not lease_id:
        return
    try:
        lid = int(lease_id)
    except (TypeError, ValueError):
        return
    from analyst.ledger_state_write_8510 import persist_ledger_write

    def _write(conn: sqlite3.Connection) -> None:
        ensure_homework_ledger_tables(conn)
        conn.execute(
            "UPDATE homework_entry_lease SET released_at=? WHERE lease_id=? AND released_at IS NULL",
            (datetime.now(IST).isoformat(), lid),
        )

    try:
        persist_ledger_write(str(ledger_db), _write, retries=2)
    except sqlite3.Error:
        pass