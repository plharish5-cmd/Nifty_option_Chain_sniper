"""Finalize PAPER EXIT_PENDING rows stuck longer than a few seconds (live monitor loop)."""
from __future__ import annotations

import logging
import sqlite3
import time
from typing import Any

log = logging.getLogger("paper_exit_pending_sweep_8510")

STALE_EXIT_PENDING_SEC = 5.0


def mark_paper_exit_pending(backend: Any, position_id: str) -> None:
    mono = getattr(backend, "_paper_exit_pending_mono", None)
    if mono is None:
        mono = {}
        backend._paper_exit_pending_mono = mono
    mono[str(position_id)] = time.monotonic()


async def sweep_stale_paper_exit_pending(
    backend: Any,
    *,
    max_age_sec: float = STALE_EXIT_PENDING_SEC,
) -> int:
    """Force-close PAPER EXIT_PENDING older than max_age_sec. Returns count finalized."""
    try:
        with sqlite3.connect(backend.ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM positions WHERE status='EXIT_PENDING'"
            ).fetchall()
    except sqlite3.Error as exc:
        log.debug("sweep read failed: %s", exc)
        return 0

    mono = getattr(backend, "_paper_exit_pending_mono", None) or {}
    backend._paper_exit_pending_mono = mono
    now = time.monotonic()
    finalized = 0
    for r in rows:
        row = dict(r)
        if backend._position_live_filled(row):
            continue
        pid = str(row.get("position_id") or "")
        if not pid:
            continue
        since = mono.get(pid)
        if since is None:
            mono[pid] = now
            continue
        if (now - float(since)) < float(max_age_sec):
            continue
        reason = str(row.get("exit_reason") or "EXIT_PENDING_SWEEP")
        res = await backend._close_position_with_broker(row, reason, spot_exit=None)
        if res.get("ok"):
            finalized += 1
            mono.pop(pid, None)
            log.info(
                "PAPER EXIT_PENDING sweep closed %s after %.1fs (reason=%s)",
                pid,
                now - since,
                reason,
            )
    return finalized