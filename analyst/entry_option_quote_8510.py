"""Synchronous REST LTP fallback before abandoning an option entry."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

log = logging.getLogger("entry_option_quote_8510")


async def ensure_option_ltp(
    backend: Any,
    security_id: Any,
    *,
    trading_symbol: str = "",
) -> Tuple[Optional[float], str]:
    """
    Resolve LTP for security_id: cache → REST POST /marketfeed/ltp → warm list.
  Returns (price, source).
    """
    sid = str(security_id or "").strip()
    if not sid.isdigit():
        return None, "invalid_sid"
    broker = getattr(backend, "broker", None)
    live: Dict[str, float] = {}
    try:
        from analyst.position_contract_lock_8510 import ltp_for_locked_position

        row = {
            "locked_security_id": sid,
            "security_id": sid,
            "locked_trading_symbol": trading_symbol,
            "symbol": trading_symbol,
        }
        cache = dict(getattr(broker, "_ltp_cache", {}) or {})
        quotes = (getattr(backend, "cached_telemetry", {}) or {}).get("quotes") or {}
        for k, v in quotes.items():
            if isinstance(v, (int, float)):
                cache[str(k)] = float(v)
            elif isinstance(v, dict):
                for kk in ("last_price", "ltp", "bid"):
                    if v.get(kk):
                        cache[str(k)] = float(v[kk])
                        break
        px, src = ltp_for_locked_position(row, cache, fallback_entry=0.0)
        if src == "LIVE_QUOTE" and float(px) > 0:
            return float(px), "locked_ltp"
    except Exception:
        pass

    if broker and callable(getattr(broker, "is_configured", None)) and broker.is_configured():
        try:
            from analyst.dhan_spot_rest_fallback_8510 import entry_rest_ltp_lookup

            prices, err = await entry_rest_ltp_lookup(
                broker, {"NSE_FNO": [int(sid)]}, min_interval=1.0
            )
            if prices:
                p = float(prices.get(sid) or prices.get(str(int(sid))) or 0.0)
                if p > 0:
                    broker._ltp_cache[str(sid)] = p
                    try:
                        from analyst.option_warmth_8510 import register_warm_security_id

                        register_warm_security_id(backend, int(sid))
                    except Exception:
                        pass
                    return p, "entry_rest_ltp"
            if err:
                log.warning("Entry REST LTP miss for %s: %s", sid, err)
        except Exception as exc:
            log.warning("Entry REST LTP failed for %s: %s", sid, type(exc).__name__)

    try:
        quotes = await broker.get_marketfeed_ltp({"NSE_FNO": [int(sid)]})
        p = float((quotes or {}).get(sid) or (quotes or {}).get(str(int(sid))) or 0.0)
        if p > 0:
            broker._ltp_cache[str(sid)] = p
            return p, "marketfeed_ltp"
    except Exception:
        pass
    return None, "missing"