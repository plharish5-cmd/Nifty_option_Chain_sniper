"""Shared SQLite pragmas for terminal8510 ledger.sqlite3 (WAL, busy_timeout)."""
from __future__ import annotations

import sqlite3

DEFAULT_BUSY_TIMEOUT_MS = 5000


def apply_ledger_pragmas(
    conn: sqlite3.Connection,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> None:
    """Enable WAL + normal sync so readers do not block writers for long."""
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")


def connect_ledger(
    db_path: str,
    *,
    read_only: bool = False,
    timeout_sec: float = 5.0,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(
            f"file:{db_path}?mode=ro",
            uri=True,
            timeout=float(timeout_sec),
        )
    else:
        conn = sqlite3.connect(db_path, timeout=float(timeout_sec))
    apply_ledger_pragmas(conn, busy_timeout_ms=busy_timeout_ms)
    return conn