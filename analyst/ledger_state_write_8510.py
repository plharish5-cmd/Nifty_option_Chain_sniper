"""Durable small-table writes on ledger.sqlite3 (WAL + busy_timeout + IMMEDIATE)."""
from __future__ import annotations

import sqlite3
import time
from typing import Callable, Optional, TypeVar

from analyst.ledger_sqlite_8510 import begin_immediate_write, connect_ledger

T = TypeVar("T")


def persist_ledger_write(
    db_path: str,
    write_fn: Callable[[sqlite3.Connection], Optional[T]],
    *,
    retries: int = 4,
    busy_timeout_ms: int = 5000,
) -> Optional[T]:
    """Run write_fn(conn) under BEGIN IMMEDIATE with short lock retries."""
    last_exc: Optional[BaseException] = None
    for attempt in range(max(1, int(retries))):
        conn = connect_ledger(str(db_path), busy_timeout_ms=busy_timeout_ms)
        try:
            begin_immediate_write(conn)
            out = write_fn(conn)
            conn.commit()
            return out
        except sqlite3.OperationalError as exc:
            last_exc = exc
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if "locked" not in str(exc).lower() or attempt >= retries - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
    if last_exc:
        raise last_exc
    return None