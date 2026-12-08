"""Lock exact option contract (security_id + strike) for entry, exit recovery, and MTM."""
from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple


def strike_from_contract(contract: Optional[Dict[str, Any]], symbol: str = "") -> Optional[float]:
    if isinstance(contract, dict):
        for key in ("strike", "SEM_STRIKE_PRICE", "strike_price"):
            v = contract.get(key)
            if v is not None:
                try:
                    f = float(v)
                    if f > 0:
                        return f
                except (TypeError, ValueError):
                    pass
    sym = str(symbol or (contract or {}).get("symbol") or (contract or {}).get("trading_symbol") or "")
    m = re.search(r"(\d{4,6})\s*(CE|PE)\b", sym.upper())
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return None


def contract_lock_fields(
    contract: Dict[str, Any],
    security_id: str,
    trading_symbol: str,
) -> Dict[str, Any]:
    """Persist immutable contract identity on the open position row."""
    sid = str(security_id or contract.get("security_id") or "").strip()
    sym = str(trading_symbol or contract.get("symbol") or contract.get("trading_symbol") or "").strip()
    stk = strike_from_contract(contract, sym)
    return {
        "locked_security_id": sid,
        "locked_trading_symbol": sym,
        "locked_strike": stk,
    }


def position_locked_security_id(p: Dict[str, Any]) -> str:
    """Canonical security_id for quotes — never substitute another contract."""
    for key in ("locked_security_id", "security_id"):
        v = str(p.get(key) or "").strip()
        if v:
            return v
    return ""


def ltp_for_locked_position(
    p: Dict[str, Any],
    live_quotes: Dict[str, float],
    *,
    fallback_entry: float = 0.0,
) -> Tuple[float, str]:
    """Price MTM / EXIT RECOVERED from the locked contract only."""
    sid = position_locked_security_id(p)
    if not sid:
        return float(fallback_entry or p.get("entry_price") or 0.0), "NO_LOCKED_SID"
    px = live_quotes.get(sid)
    if px is None:
        px = live_quotes.get(str(int(sid)) if sid.isdigit() else sid)
    if px is not None and float(px) > 0:
        return float(px), "LIVE_QUOTE"
    prev = float(p.get("current_ltp") or p.get("entry_price") or fallback_entry or 0.0)
    return prev, "STALE_LOCKED_ONLY"


def option_premium_sanity_guard(
    *,
    premium: float,
    contract: Dict[str, Any],
    spot: float,
    inst_mgr: Any,
    band_lo: float = 150.0,
    band_hi: float = 280.0,
    max_divergence_pct: float = 35.0,
) -> Tuple[bool, str]:
    """Reject strikes whose premium diverges >35% from ATM/near-ATM ₹150–₹280 band."""
    if premium <= 0 or spot <= 0 or inst_mgr is None:
        return True, ""
    try:
        step = 50.0
        atm = float(round(spot / step) * step)
        expiry = inst_mgr.get_nearest_expiry()
        if not expiry:
            return True, ""
        refs = []
        for st in (atm - step, atm, atm + step):
            for ot in ("CE", "PE"):
                c = inst_mgr.resolve_option(expiry, float(st), ot)
                if not c:
                    continue
                px = float(c.get("ltp") or c.get("last_price") or 0.0)
                if band_lo <= px <= band_hi:
                    refs.append(px)
        if not refs:
            return True, ""
        ref = sum(refs) / len(refs)
        if ref <= 0:
            return True, ""
        div_pct = abs(float(premium) - ref) / ref * 100.0
        if div_pct > float(max_divergence_pct):
            stk = strike_from_contract(contract)
            return False, (
                f"Option premium sanity: ₹{premium:.2f} diverges {div_pct:.1f}% "
                f"from ATM band ref ₹{ref:.2f} (strike {stk})"
            )
        return True, ""
    except Exception as exc:
        return True, f"sanity_skip:{type(exc).__name__}"