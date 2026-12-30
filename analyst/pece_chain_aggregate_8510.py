"""StockMojo-parity option-chain aggregates from one Dhan optionchain payload (raw contracts)."""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0:
        return None
    return f


def _spot_from_chain(data: Dict[str, Any], spot_hint: Optional[float]) -> Optional[float]:
    if spot_hint is not None and spot_hint > 0:
        return float(spot_hint)
    for key in ("last_price", "underlying_price", "spot_price"):
        v = _num((data or {}).get(key))
        if v and v > 0:
            return v
    return None


def aggregate_pece_chain_fields(
    oc: Dict[str, Any],
    *,
    strikes_each_side: Optional[int] = None,
    spot_hint: Optional[float] = None,
    data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Sum OI / previous_oi / volume across whole expiry or ATM ±N strikes (raw qty, not lots)."""
    spot = _spot_from_chain(data or {}, spot_hint)
    keys: list = []
    for strike_s in oc.keys():
        try:
            keys.append((float(strike_s), strike_s))
        except (TypeError, ValueError):
            continue
    keys.sort(key=lambda x: x[0])
    if strikes_each_side is not None and spot and strikes_each_side >= 0:
        band = []
        for strike_f, strike_s in keys:
            if abs(strike_f - spot) <= float(strikes_each_side) * 50.0:
                band.append(strike_s)
        use_keys = band if band else [k[1] for k in keys]
    else:
        use_keys = [k[1] for k in keys]

    tot = {"ce_oi": 0.0, "pe_oi": 0.0, "ce_vol": 0.0, "pe_vol": 0.0}
    chg = {"ce": 0.0, "pe": 0.0}
    for strike_s in use_keys:
        legs = oc.get(strike_s)
        if not isinstance(legs, dict):
            continue
        for kind in ("ce", "pe"):
            leg = legs.get(kind)
            if not isinstance(leg, dict):
                continue
            oi = _num(leg.get("oi"))
            prior = _num(leg.get("previous_oi"))
            vol = _num(leg.get("volume"))
            if oi is None or prior is None:
                continue
            if kind == "ce":
                tot["ce_oi"] += oi
                chg["ce"] += oi - prior
                if vol is not None:
                    tot["ce_vol"] += vol
            else:
                tot["pe_oi"] += oi
                chg["pe"] += oi - prior
                if vol is not None:
                    tot["pe_vol"] += vol

    oi_pcr = (tot["pe_oi"] / tot["ce_oi"]) if tot["ce_oi"] > 0 and tot["pe_oi"] > 0 else None
    vol_pcr = (tot["pe_vol"] / tot["ce_vol"]) if tot["ce_vol"] > 0 and tot["pe_vol"] > 0 else None
    return {
        "put_oi_chg_day_raw": chg["pe"],
        "call_oi_chg_day_raw": chg["ce"],
        "pe_ce_day_raw": chg["pe"] - chg["ce"],
        "total_oi_ce_raw": tot["ce_oi"],
        "total_oi_pe_raw": tot["pe_oi"],
        "total_vol_ce_raw": tot["ce_vol"],
        "total_vol_pe_raw": tot["pe_vol"],
        "oi_pcr": oi_pcr,
        "vol_pcr": vol_pcr,
        "strikes_each_side": strikes_each_side,
        "strike_count_used": len(use_keys),
        "spot_used": spot,
    }