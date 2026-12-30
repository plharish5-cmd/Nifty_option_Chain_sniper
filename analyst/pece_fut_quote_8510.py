"""Parse active NIFTY near-month futures LTP + OI from /marketfeed/quote (no optionchain)."""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple

LAKHS = 100_000.0


def parse_fut_quote_row(q: Dict[str, Any]) -> Dict[str, Optional[float]]:
    if not isinstance(q, dict):
        return {"fut_ltp": None, "fut_oi": None, "fut_oi_prev": None, "fut_oi_chg_day": None}
    ltp = q.get("last_price")
    oi = q.get("oi") if q.get("oi") is not None else q.get("open_interest")
    prev = q.get("previous_oi") if q.get("previous_oi") is not None else q.get("prev_oi")
    try:
        ltp_f = float(ltp) if ltp not in (None, "") else None
    except (TypeError, ValueError):
        ltp_f = None
    oi_f = _f(oi)
    prev_f = _f(prev)
    chg = None
    if oi_f is not None and prev_f is not None:
        chg = (oi_f - prev_f) / LAKHS
    return {
        "fut_ltp": ltp_f,
        "fut_oi": oi_f,
        "fut_oi_prev": prev_f,
        "fut_oi_chg_day": chg,
    }


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return x


def fut_from_quote_map(quote_map: Dict[str, Dict[str, Any]], fut_sec_id: int) -> Dict[str, Optional[float]]:
    row = quote_map.get(str(int(fut_sec_id))) or quote_map.get(str(fut_sec_id)) or {}
    return parse_fut_quote_row(row)