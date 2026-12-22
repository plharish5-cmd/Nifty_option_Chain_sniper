"""Execution book labels for UI/export (live fill vs paper-only)."""
from __future__ import annotations

from typing import Any, Dict


def position_had_live_fill(row: Dict[str, Any]) -> bool:
    if int(row.get("live_filled") or 0) == 1:
        return True
    oid = str(row.get("live_order_id") or "").strip()
    return bool(oid and oid not in ("0", "None", "null"))


def execution_book_label(row: Dict[str, Any]) -> str:
    if position_had_live_fill(row):
        return "REAL ALGO"
    mode = str(row.get("mode") or row.get("execution_mode") or "").upper()
    if mode in ("BOTH", "ALGO_LIVE_ONLY") or ("LIVE" in mode and "PAPER" not in mode):
        return "PAPER (LIVE REJECTED)"
    if mode == "LIVE_ALLOWED":
        return "PAPER (LIVE REJECTED)"
    return "PAPER"


def enrich_position_execution_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["live_filled"] = int(out.get("live_filled") or 0)
    label = execution_book_label(out)
    out["execution_book_label"] = label
    out["price_type"] = "REAL_ALGO_MASTER" if label == "REAL ALGO" else (
        "PAPER_LIVE_REJECTED" if "REJECTED" in label else "PAPER_ONLY"
    )
    return out