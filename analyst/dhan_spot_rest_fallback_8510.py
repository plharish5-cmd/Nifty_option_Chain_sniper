"""On-demand Dhan REST LTP for stale WebSocket spot / option quotes at entry only."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from analyst.ema8_display_audit_8510 import spot_quote_stale

log = logging.getLogger("dhan_spot_rest_fallback_8510")

IST = timezone(timedelta(hours=5, minutes=30))

NIFTY_IDX_SEC_ID = 13
MIN_REST_INTERVAL_SEC = 1.5
KEEPALIVE_REST_MIN_INTERVAL_SEC = 2.5
REST_CACHE_TTL_SEC = 2.0
REST_TIMEOUT_SEC = 2.5
SPOT_CONNECT_TIMEOUT_BURST = 2
SPOT_CONNECT_TIMEOUT_COOLDOWN_SEC = 4.0
SPOT_MAX_AGE_SEC = 5.0
ENTRY_TRUST_CACHED_SPOT_SEC = 15.0
MIN_VALID_NIFTY_SPOT = 10000.0
# Keep-alive refreshes BEFORE the entry-block threshold so spot is already fresh
# when a touch arrives, instead of a single cold at-entry REST attempt.
SPOT_KEEPALIVE_AGE_SEC = 3.5

_keepalive_rest_inflight: bool = False
_spot_connect_timeout_streak: int = 0
_spot_connect_timeout_cooldown_until_mono: float = 0.0


def _reset_throttle_for_tests() -> None:
    global _keepalive_rest_inflight, _spot_connect_timeout_streak, _spot_connect_timeout_cooldown_until_mono
    from analyst.dhan_ipv4_guard_8510 import reset_pooled_clients_for_tests
    from analyst.marketfeed_scheduler_8510 import _reset_for_tests

    _reset_for_tests()
    _keepalive_rest_inflight = False
    _spot_connect_timeout_streak = 0
    _spot_connect_timeout_cooldown_until_mono = 0.0
    reset_pooled_clients_for_tests()


def _spot_connect_timeout_cooldown_active() -> bool:
    return time.monotonic() < float(_spot_connect_timeout_cooldown_until_mono or 0.0)


def _record_spot_connect_timeout() -> None:
    global _spot_connect_timeout_streak, _spot_connect_timeout_cooldown_until_mono
    _spot_connect_timeout_streak += 1
    if _spot_connect_timeout_streak >= SPOT_CONNECT_TIMEOUT_BURST:
        _spot_connect_timeout_cooldown_until_mono = (
            time.monotonic() + float(SPOT_CONNECT_TIMEOUT_COOLDOWN_SEC)
        )
        _spot_connect_timeout_streak = 0
        log.warning(
            "Spot REST fallback: %d connect timeouts — skipping marketfeed lock for %.0fs",
            SPOT_CONNECT_TIMEOUT_BURST,
            SPOT_CONNECT_TIMEOUT_COOLDOWN_SEC,
        )


def _clear_spot_connect_timeout_streak() -> None:
    global _spot_connect_timeout_streak
    _spot_connect_timeout_streak = 0


def _parse_ltp_payload(data: Any) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if not isinstance(data, dict):
        return out
    for _seg, sec_map in data.items():
        if not isinstance(sec_map, dict):
            continue
        for sid, quote in sec_map.items():
            if isinstance(quote, dict) and quote.get("last_price") not in (None, ""):
                try:
                    px = float(quote["last_price"])
                    if px > 0:
                        out[str(sid)] = px
                except (TypeError, ValueError):
                    continue
    return out


def _error_from_body(body: Any, status_code: int) -> str:
    if status_code == 429:
        return "RL001"
    if not isinstance(body, dict):
        return f"HTTP {status_code}"
    for key in ("errorCode", "error_code", "internalErrorCode", "internal_error_code"):
        code = str(body.get(key) or "").strip().upper()
        if code:
            return code
    for key in ("remarks", "message", "error", "errorMessage"):
        msg = str(body.get(key) or "")
        if "RL001" in msg.upper():
            return "RL001"
    return f"HTTP {status_code}" if status_code != 200 else "invalid JSON"


async def entry_rest_ltp_lookup(
    broker: Any,
    segment_ids: Dict[str, List[int]],
    *,
    min_interval: float = MIN_REST_INTERVAL_SEC,
) -> Tuple[Dict[str, float], Optional[str]]:
    """Rate-limited POST /v2/marketfeed/ltp for entry recovery. Returns ({sec_id: price}, error).

    Serialised through the shared per-account marketfeed arbiter so the spot
    keep-alive, entry recovery, paper quotes and broker LTP calls all share one
    1-req/s budget. Cache freshness is PER-SYMBOL, so a spot refresh never
    renews an option quote's age.
    """
    from analyst.marketfeed_scheduler_8510 import get_gate

    req_sids = [str(s) for sids in segment_ids.values() if isinstance(sids, list) for s in sids]

    if not callable(getattr(broker, "is_configured", None)) or not broker.is_configured():
        return {}, "broker not configured"

    base = str(getattr(broker, "base_url", "") or "").rstrip("/")
    headers_fn = getattr(broker, "_headers", None)
    if not base or not callable(headers_fn):
        return {}, "broker not configured"

    gate = get_gate(broker, min_interval=float(min_interval))

    # Fresh per-symbol cache for exactly the requested ids → no HTTP.
    cached = gate.cached_prices(req_sids, REST_CACHE_TTL_SEC) if req_sids else None
    if cached is not None:
        return dict(cached), None

    # Shared 429 backoff — serve cache if any, else report throttle without hitting the API.
    if gate.in_backoff():
        return {}, "rate limited (backoff)"

    if _spot_connect_timeout_cooldown_active():
        return {}, "connect timeout cooldown"

    try:
        import httpx

        from analyst.dhan_ipv4_guard_8510 import (
            dhan_ipv4_timeout,
            get_pooled_ipv4_async_client,
            reset_pooled_ipv4_async_client,
        )

        req_timeout = dhan_ipv4_timeout(connect=5.0, read=REST_TIMEOUT_SEC, write=REST_TIMEOUT_SEC, pool=2.0)

        # Reservation is held across the await: a second coroutine blocks here
        # and then spaces off THIS send, instead of both firing in one second.
        async with gate.slot():
            from analyst.dhan_cross_process_pace_8510 import note_dhan_rate_limited, paced_dhan_request_async

            async with paced_dhan_request_async("marketfeed"):
                client = get_pooled_ipv4_async_client()
                res = await client.post(
                    f"{base}/marketfeed/ltp",
                    json=segment_ids,
                    headers=headers_fn(),
                    timeout=req_timeout,
                )
            body = {}
            try:
                body = res.json()
            except Exception:
                body = {}
            if res.status_code == 429:
                note_dhan_rate_limited("marketfeed")
                gate.note_rate_limited()
                return {}, _error_from_body(body, res.status_code)
            if res.status_code == 401:
                note = getattr(broker, "note_dhan_token_expired_401", None)
                if callable(note):
                    note("/marketfeed/ltp")
                return {}, "DHAN_TOKEN_EXPIRED_401"
            if res.status_code != 200:
                return {}, _error_from_body(body, res.status_code)
            data = body.get("data") if isinstance(body, dict) else None
            prices = _parse_ltp_payload(data)
            if not prices:
                return {}, _error_from_body(body, res.status_code)
            from analyst.dhan_cross_process_pace_8510 import note_dhan_request_success

            note_dhan_request_success("marketfeed")
            _clear_spot_connect_timeout_streak()
            gate.note_success()
            gate.store_prices(prices)
            return dict(prices), None
    except httpx.ConnectTimeout as exc:
        reset_pooled_ipv4_async_client()
        _record_spot_connect_timeout()
        log.warning("Entry REST LTP connect timeout: %s", exc)
        return {}, "timeout"
    except httpx.TransportError as exc:
        reset_pooled_ipv4_async_client()
        err_txt = str(exc).strip() or repr(exc)
        log.warning("Entry REST LTP transport error: %s", err_txt)
        return {}, err_txt or type(exc).__name__
    except Exception as exc:
        err_txt = str(exc).strip() or repr(exc)
        log.warning("Entry REST LTP fallback failed: %s", err_txt)
        if "timeout" in err_txt.lower():
            reset_pooled_ipv4_async_client()
            _record_spot_connect_timeout()
            return {}, "timeout"
        return {}, err_txt or type(exc).__name__


def trusted_cached_nifty_spot(
    spot_blob: Optional[Dict[str, Any]],
    *,
    max_age_sec: float = ENTRY_TRUST_CACHED_SPOT_SEC,
) -> Tuple[Optional[float], Optional[float]]:
    """Recent in-memory/WebSocket spot usable for entry (avoids false STALE rejects)."""
    if not isinstance(spot_blob, dict):
        return None, None
    try:
        px = float(spot_blob.get("price") or 0.0)
    except (TypeError, ValueError):
        return None, None
    if px <= MIN_VALID_NIFTY_SPOT:
        return None, None
    try:
        ue = float(spot_blob.get("updated_epoch") or 0.0)
    except (TypeError, ValueError):
        return None, None
    if ue <= 0:
        return None, None
    age = time.time() - ue
    if age > float(max_age_sec):
        return None, age
    return px, age


def spot_blob_needs_rest_fallback(spot_blob: Optional[Dict[str, Any]]) -> Tuple[bool, Optional[float]]:
    blob = spot_blob if isinstance(spot_blob, dict) else {}
    if blob.get("is_stale") is True:
        stale, age = spot_quote_stale(blob, max_age_sec=SPOT_MAX_AGE_SEC)
        return True, age
    stale, age = spot_quote_stale(blob, max_age_sec=SPOT_MAX_AGE_SEC)
    return stale, age


async def recover_nifty_spot_for_entry(
    backend: Any,
    *,
    market_open: bool,
) -> Tuple[bool, str]:
    """Try REST NIFTY spot when WebSocket/cache is stale (>5s). Fail closed on miss."""
    if not market_open:
        return True, ""
    blob = (getattr(backend, "cached_telemetry", None) or {}).get("spot")
    trusted_px, trusted_age = trusted_cached_nifty_spot(blob)
    if trusted_px is not None:
        _apply_spot_to_backend(backend, trusted_px)
        if trusted_age is not None and trusted_age > SPOT_MAX_AGE_SEC:
            log.info(
                "Spot entry using cached NIFTY %.2f (%.1fs old, trusted <=%.0fs)",
                trusted_px,
                trusted_age,
                ENTRY_TRUST_CACHED_SPOT_SEC,
            )
        return True, ""

    needs, age = spot_blob_needs_rest_fallback(blob)
    if not needs:
        return True, ""
    prices, err = await entry_rest_ltp_lookup(
        backend.broker,
        {"IDX_I": [NIFTY_IDX_SEC_ID]},
    )
    spot = float(prices.get(str(NIFTY_IDX_SEC_ID)) or prices.get(NIFTY_IDX_SEC_ID) or 0.0)
    if err or spot <= 0:
        trusted_px, trusted_age = trusted_cached_nifty_spot(blob)
        if trusted_px is not None:
            _apply_spot_to_backend(backend, trusted_px)
            age_txt = f"{trusted_age:.1f}s" if trusted_age is not None else "unknown"
            log.info(
                "Spot entry using cached NIFTY %.2f after REST miss (%s); age %s",
                trusted_px,
                err or "no price",
                age_txt,
            )
            return True, f"Using cached spot ({age_txt}); REST failed"
        age_s = f"{age:.1f}s" if age is not None else "unknown"
        return False, f"Spot feed STALE ({age_s}) — REST fallback failed"
    now = time.time()
    telem = getattr(backend, "cached_telemetry", None)
    if not isinstance(telem, dict):
        telem = {}
        backend.cached_telemetry = telem
    prev = telem.get("spot") if isinstance(telem.get("spot"), dict) else {}
    telem["spot"] = {
        **prev,
        "price": spot,
        "is_stale": False,
        "status": "LIVE",
        "updated_epoch": now,
        "time_ist": datetime.now(IST).strftime("%H:%M:%S IST"),
        "rest_fallback_recovered": True,
    }
    broker = getattr(backend, "broker", None)
    if broker is not None:
        broker._ltp_cache[str(NIFTY_IDX_SEC_ID)] = spot
        broker._cache_timestamps[str(NIFTY_IDX_SEC_ID)] = now
    log.info("Spot recovered via Dhan REST fallback (%.2f)", spot)
    return True, "Spot recovered via Dhan REST fallback"


def _apply_spot_to_backend(backend: Any, spot: float) -> None:
    """Write a recovered spot into cached_telemetry + broker LTP cache as a LIVE quote."""
    now = time.time()
    telem = getattr(backend, "cached_telemetry", None)
    if not isinstance(telem, dict):
        telem = {}
        backend.cached_telemetry = telem
    prev = telem.get("spot") if isinstance(telem.get("spot"), dict) else {}
    telem["spot"] = {
        **prev,
        "price": spot,
        "is_stale": False,
        "status": "LIVE",
        "updated_epoch": now,
        "time_ist": datetime.now(IST).strftime("%H:%M:%S IST"),
        "rest_fallback_recovered": True,
    }
    broker = getattr(backend, "broker", None)
    if broker is not None:
        try:
            broker._ltp_cache[str(NIFTY_IDX_SEC_ID)] = spot
            broker._cache_timestamps[str(NIFTY_IDX_SEC_ID)] = now
        except Exception:
            pass


async def keepalive_nifty_spot(backend: Any, *, market_open: bool) -> bool:
    """Proactive background spot refresh: when the WebSocket spot is older than
    SPOT_KEEPALIVE_AGE_SEC (or 1.0s in 15m bar-boundary window), pull REST LTP."""
    global _keepalive_rest_inflight
    if not market_open:
        return False
    from analyst.spot_boundary_8510 import spot_keepalive_max_age_sec

    max_age = spot_keepalive_max_age_sec()
    blob = (getattr(backend, "cached_telemetry", None) or {}).get("spot")
    stale, _age = spot_quote_stale(blob if isinstance(blob, dict) else {}, max_age_sec=max_age)
    if not stale and not (isinstance(blob, dict) and blob.get("is_stale") is True):
        return False
    if _keepalive_rest_inflight:
        return False
    _keepalive_rest_inflight = True
    try:
        prices, err = await entry_rest_ltp_lookup(
            backend.broker,
            {"IDX_I": [NIFTY_IDX_SEC_ID]},
            min_interval=KEEPALIVE_REST_MIN_INTERVAL_SEC,
        )
        if err:
            return False
        spot = float(prices.get(str(NIFTY_IDX_SEC_ID)) or prices.get(NIFTY_IDX_SEC_ID) or 0.0)
        if spot <= 0:
            return False
        _apply_spot_to_backend(backend, spot)
        return True
    finally:
        _keepalive_rest_inflight = False


async def recover_option_ltp_for_entry(broker: Any, security_id: str) -> Tuple[Optional[float], Optional[str]]:
    """Single rate-limited REST lookup for an option contract LTP at entry."""
    try:
        sec_int = int(str(security_id).strip())
    except (TypeError, ValueError):
        return None, "invalid security_id"
    if sec_int <= 0:
        return None, "invalid security_id"
    prices, err = await entry_rest_ltp_lookup(broker, {"NSE_FNO": [sec_int]})
    px = float(prices.get(str(sec_int)) or prices.get(sec_int) or 0.0)
    if err or px <= 0:
        return None, err or "no price"
    return px, None