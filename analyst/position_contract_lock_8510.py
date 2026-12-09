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


def paper_exit_trigger_price(pos: Dict[str, Any], exit_reason: str = "") -> Optional[float]:
    """Conservative exit reference from the trigger that fired (target / SL rows)."""
    r = str(exit_reason or pos.get("exit_reason") or "").upper()
    if "TARGET" in r or "TGT" in r:
        tp = float(pos.get("target_price") or 0.0)
        return tp if tp > 0 else None
    if "SL" in r or "STOP" in r or "TRAIL_SL" in r:
        for key in ("sl_price", "current_trailing_sl", "initial_sl"):
            sl = float(pos.get(key) or 0.0)
            if sl > 0:
                return sl
    trig = float(pos.get("exit_trigger_price") or pos.get("exit_reference_price") or 0.0)
    return trig if trig > 0 else None


def _symbol_cache_lookup(pos: Dict[str, Any], symbol_cache: Dict[str, float]) -> Optional[float]:
    keys: List[str] = []
    for k in (pos.get("locked_trading_symbol"), pos.get("symbol"), pos.get("trading_symbol")):
        s = str(k or "").strip()
        if s:
            keys.extend([s, s.upper()])
    for k in keys:
        px = symbol_cache.get(k)
        if px is not None and float(px) > 0:
            return float(px)
    return None


async def ensure_locked_entry_ltp(
    backend: Any,
    pos: Dict[str, Any],
    live_quotes: Optional[Dict[str, float]] = None,
) -> Tuple[float, str]:
    """Warm cache / REST LTP for the locked contract before entry abort."""
    live_quotes = live_quotes or {}
    ltp, src = ltp_for_locked_position(pos, live_quotes, fallback_entry=0.0)
    if src == "LIVE_QUOTE" and float(ltp) > 0:
        return float(ltp), "locked_ltp"
    sid = position_locked_security_id(pos)
    if not sid:
        return 0.0, "NO_LOCKED_SID"
    try:
        from analyst.entry_option_quote_8510 import ensure_option_ltp

        px, qsrc = await ensure_option_ltp(
            backend,
            sid,
            trading_symbol=str(pos.get("locked_trading_symbol") or pos.get("symbol") or ""),
        )
        if px and float(px) > 0:
            return float(px), qsrc
    except Exception:
        pass
    return float(ltp or 0.0), src


def resolve_paper_exit_price(
    pos: Dict[str, Any],
    live_quotes: Dict[str, float],
    *,
    exit_reason: str = "",
    symbol_cache: Optional[Dict[str, float]] = None,
) -> Tuple[float, str, bool]:
    """
    Five-step paper exit chain. Returns (price, fallback_source, warn).
    warn=True when fallback_source is not locked_ltp (emit [PAPER_EXIT_FALLBACK]).
    """
    symbol_cache = symbol_cache or {}
    ltp, src = ltp_for_locked_position(pos, live_quotes, fallback_entry=0.0)
    if src == "LIVE_QUOTE" and float(ltp) > 0:
        return float(ltp), "locked_ltp", False
    sym_px = _symbol_cache_lookup(pos, symbol_cache)
    if sym_px is not None and sym_px > 0:
        return sym_px, "symbol_cache", True
    trig = paper_exit_trigger_price(pos, exit_reason)
    if trig is not None and trig > 0:
        return float(trig), "trigger_price", True
    mtm = float(pos.get("current_ltp") or pos.get("current_price") or 0.0)
    if mtm > 0:
        return mtm, "tracked_mtm_ltp", True
    entry = float(pos.get("entry_price") or 0.0)
    if entry > 0:
        return entry, "entry_price", True
    return 0.0, "entry_price", True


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