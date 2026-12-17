"""Shared SQLite pragmas for terminal8510 ledger.sqlite3 (WAL, busy_timeout)."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

DEFAULT_BUSY_TIMEOUT_MS = 5000
AUDIT_FAILFAST_BUSY_TIMEOUT_MS = 20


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


def begin_immediate_write(conn: sqlite3.Connection) -> None:
    """Reserve the write lock up front for multi-statement ledger mutations."""
    conn.execute("BEGIN IMMEDIATE")


@contextmanager
def ledger_immediate_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    begin_immediate_write(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def connect_ledger_audit_failfast(db_path: str) -> sqlite3.Connection:
    """Fail-open audit append: short busy wait only (scanner loop must not stall)."""
    conn = sqlite3.connect(db_path, timeout=0.02)
    conn.execute(f"PRAGMA busy_timeout={AUDIT_FAILFAST_BUSY_TIMEOUT_MS}")
    return conn