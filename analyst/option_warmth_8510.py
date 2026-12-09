"""Pre-warm ATM ±200 option quotes (CE/PE, 50-pt steps) for entry reliability."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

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


def _today_iso() -> str:
    from datetime import date

    return date.today().isoformat()


def collect_active_warm_expiries(inst_mgr: Any, extra_expiries: List[str]) -> List[str]:
    """Nearest weekly plus configured / monthly expiries still tradable."""
    expiries: set = set()
    today = _today_iso()
    if inst_mgr is not None:
        try:
            ne = inst_mgr.get_nearest_expiry()
            if ne and str(ne) >= today:
                expiries.add(str(ne))
        except Exception as exc:
            log.debug("nearest expiry: %s", exc)
        for exp in getattr(inst_mgr, "cached_expiries", None) or []:
            es = str(exp or "")
            if es and es >= today:
                expiries.add(es)
    for exp in extra_expiries or []:
        es = str(exp or "").strip()
        if es and es >= today:
            expiries.add(es)
    return sorted(expiries)


def collect_warm_security_ids(
    inst_mgr: Any,
    spot: float,
    *,
    expiries: Optional[List[str]] = None,
) -> Tuple[List[int], Dict[str, float]]:
    """Resolve CE+PE security_ids for ATM ± radius strikes across active expiries."""
    sids: List[int] = []
    meta: Dict[str, float] = {}
    if spot <= 0 or inst_mgr is None:
        return sids, meta
    if not expiries:
        expiries = collect_active_warm_expiries(inst_mgr, [])
    try:
        for expiry in expiries:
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


def locked_sids_from_ledger(ledger_db: Any) -> List[int]:
    """Every OPEN / EXIT_PENDING row's locked (or fallback) security_id."""
    import sqlite3

    from analyst.position_contract_lock_8510 import position_locked_security_id

    out: List[int] = []
    try:
        with sqlite3.connect(ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM positions WHERE status IN ('OPEN', 'EXIT_PENDING')"
            ).fetchall()
        for r in rows:
            ls = position_locked_security_id(dict(r))
            if ls.isdigit():
                i = int(ls)
                if i not in out:
                    out.append(i)
    except Exception as exc:
        log.debug("locked_sids_from_ledger: %s", exc)
    return out


def register_warm_security_id(backend: Any, security_id: int) -> None:
    """Remember a security_id for the next warmth poll (entry-time quote recovery)."""
    try:
        sid = int(security_id)
    except (TypeError, ValueError):
        return
    bag = getattr(backend, "_extra_warm_security_ids", None)
    if bag is None:
        bag = set()
        backend._extra_warm_security_ids = bag
    bag.add(sid)


async def refresh_warm_option_ltps(backend: Any) -> int:
    """Batched LTP poll for warm strikes + open position locked contracts."""
    spot = float((getattr(backend, "cached_telemetry", {}) or {}).get("spot", {}).get("price") or 0.0)
    if spot <= 0:
        spot = float(getattr(backend.broker, "_ltp_cache", {}).get("13", 0.0) or 0.0)
    inst_mgr = getattr(backend, "inst_mgr", None)
    extra_exp: List[str] = []
    scanner_exp = str((getattr(backend, "scanner_cfg", {}) or {}).get("option_expiry") or "").strip()
    if scanner_exp:
        extra_exp.append(scanner_exp)
    expiries = collect_active_warm_expiries(inst_mgr, extra_exp)
    sids, _ = collect_warm_security_ids(inst_mgr, spot, expiries=expiries)
    for i in locked_sids_from_ledger(getattr(backend, "ledger_db", None)):
        if i not in sids:
            sids.append(i)
    for i in getattr(backend, "_extra_warm_security_ids", set()) or set():
        try:
            ii = int(i)
        except (TypeError, ValueError):
            continue
        if ii not in sids:
            sids.append(ii)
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