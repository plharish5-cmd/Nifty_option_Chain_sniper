"""Recover stuck PAPER EXIT_PENDING rows using the 5-step exit price chain."""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List

log = logging.getLogger("paper_exit_recovery_8510")


def is_paper_ledger_row(row: Dict[str, Any]) -> bool:
    from analyst.prior_session_position_reconcile_8510 import is_paper_ledger_mode

    if not is_paper_ledger_mode(row.get("mode")):
        return False
    flag = row.get("live_filled")
    if flag is not None:
        try:
            return int(flag) != 1
        except (TypeError, ValueError):
            pass
    return True


def paper_close_scorecard(ledger_db: Any) -> Dict[str, Any]:
    """Closed paper trades; exclude entry_price fallback from clean win-rate / net."""
    try:
        with sqlite3.connect(ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT net_pnl, gross_pnl, fallback_source, mode, live_filled
                FROM positions
                WHERE status='CLOSED'
                """
            ).fetchall()
    except sqlite3.Error as exc:
        log.debug("paper scorecard read failed: %s", exc)
        return {"degraded_fills": 0, "clean_trades": 0, "clean_net_pnl": 0.0, "clean_win_rate_pct": None}

    paper_rows = [dict(r) for r in rows if is_paper_ledger_row(dict(r))]
    degraded = sum(1 for r in paper_rows if str(r.get("fallback_source") or "") == "entry_price")
    clean = [r for r in paper_rows if str(r.get("fallback_source") or "") != "entry_price"]
    nets = [float(r.get("net_pnl") or 0) for r in clean]
    wins = sum(1 for n in nets if n > 0)
    clean_n = len(clean)
    wr = round(100.0 * wins / clean_n, 1) if clean_n else None
    return {
        "degraded_fills": degraded,
        "closed_trades": len(paper_rows),
        "clean_trades": clean_n,
        "clean_net_pnl": round(sum(nets), 2),
        "clean_win_rate_pct": wr,
    }