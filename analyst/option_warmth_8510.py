"""Pre-warm ATM ±200 option quotes (CE/PE, 50-pt steps) for entry reliability."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Tuple

log = logging.getLogger("option_warmth_8510")

WARM_SPOT_RADIUS = 200
WARM_STRIKE_STEP = 50


def warm_strike_list(spot: float, *, radius: int = WARM_SPOT_RADIUS, step: int = WARM_STRIKE_STEP) -> List[float]:
    if spot <= 0:
        return []
    atm = int(round(spot / step) * step)
    lo = atm - int(radius)
    hi = atm + int(radius)
    return [float(x) for x in range(lo, hi + 1, step)]


def collect_warm_security_ids(inst_mgr: Any, spot: float) -> Tuple[List[int], Dict[str, float]]:
    """Resolve CE+PE security_ids for ATM ± radius strikes."""
    sids: List[int] = []
    meta: Dict[str, float] = {}
    if spot <= 0 or inst_mgr is None:
        return sids, meta
    try:
        expiry = inst_mgr.get_nearest_expiry()
        if not expiry:
            return sids, meta
        for st in warm_strike_list(spot):
            for ot in ("CE", "PE"):
                c = inst_mgr.resolve_option(expiry, st, ot)
                if not c or not c.get("security_id"):
                    continue
                try:
                    sid = int(c["security_id"])
                except (TypeError, ValueError):
                    continue
                if sid not in sids:
                    sids.append(sid)
                    meta[str(sid)] = st
    except Exception as exc:
        log.debug("warm strike resolve: %s", exc)
    return sids, meta


async def refresh_warm_option_ltps(backend: Any) -> int:
    """Batched LTP poll for warm strikes + open position locked contracts."""
    spot = float((getattr(backend, "cached_telemetry", {}) or {}).get("spot", {}).get("price") or 0.0)
    if spot <= 0:
        spot = float(getattr(backend.broker, "_ltp_cache", {}).get("13", 0.0) or 0.0)
    from analyst.position_contract_lock_8510 import position_locked_security_id

    sids, _ = collect_warm_security_ids(getattr(backend, "inst_mgr", None), spot)
    for p in backend.get_active_positions() if hasattr(backend, "get_active_positions") else []:
        ls = position_locked_security_id(p)
        if ls.isdigit():
            i = int(ls)
            if i not in sids:
                sids.append(i)
    if not sids or not getattr(backend, "broker", None) or not backend.broker.is_configured():
        return 0
    try:
        from analyst.dhan_spot_rest_fallback_8510 import entry_rest_ltp_lookup

        # Chunk to respect marketfeed limits
        chunk = 50
        n = 0
        for i in range(0, len(sids), chunk):
            part = sids[i : i + chunk]
            prices, err = await entry_rest_ltp_lookup(
                backend.broker, {"NSE_FNO": part}, min_interval=1.5
            )
            if err:
                log.debug("warm LTP chunk: %s", err)
                continue
            for sid, px in (prices or {}).items():
                if px and float(px) > 0:
                    backend.broker._ltp_cache[str(sid)] = float(px)
                    n += 1
        backend.__dict__["_option_warm_last_count"] = n
        return n
    except Exception as exc:
        log.debug("refresh_warm_option_ltps: %s", exc)
        return 0