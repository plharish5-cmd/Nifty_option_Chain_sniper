"""Dhan access-token health check and auto-renewal for 8510 live desk."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger("dhan_token_manager_8510")
IST = ZoneInfo("Asia/Kolkata")

PROFILE_PATH = "/profile"
RENEW_PATH = "/RenewToken"
EXPIRY_WARN_HOURS = 4.0
AUTH_ERRORS = ("401", "807", "DH-901", "DH901", "INVALID_TOKEN", "TOKEN")


async def _get_profile(broker: Any) -> tuple[Optional[Dict[str, Any]], int, str]:
    base = str(getattr(broker, "base_url", "") or "https://api.dhan.co/v2").rstrip("/")
    headers = broker._headers() if callable(getattr(broker, "_headers", None)) else {}
    try:
        from analyst.dhan_ipv4_guard_8510 import ipv4_async_client

        async with ipv4_async_client(timeout=15.0) as client:
            r = await client.get(f"{base}{PROFILE_PATH}", headers=headers)
            body_text = r.text[:400]
            try:
                body = r.json()
            except Exception:
                body = {"raw": body_text}
            return body if isinstance(body, dict) else {"raw": body_text}, int(r.status_code), body_text
    except Exception as exc:
        return None, 0, str(exc)


def _hours_to_expiry(token: str) -> Optional[float]:
    if not token or "." not in token:
        return None
    try:
        payload = token.split(".")[1]
        pad = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + pad))
        exp = data.get("exp")
        if exp is None:
            return None
        dt = datetime.fromtimestamp(float(exp), tz=timezone.utc)
        return (dt - datetime.now(timezone.utc)).total_seconds() / 3600.0
    except Exception:
        return None


def _is_auth_failure(status: int, body_text: str) -> bool:
    if status == 401:
        return True
    up = (body_text or "").upper()
    return any(x in up for x in AUTH_ERRORS)


async def _renew_token(broker: Any) -> Optional[str]:
    base = str(getattr(broker, "base_url", "") or "https://api.dhan.co/v2").rstrip("/")
    headers = broker._headers() if callable(getattr(broker, "_headers", None)) else {}
    cid = headers.get("dhanClientId") or headers.get("client-id") or ""
    extra = {"dhanClientId": cid} if cid else {}
    try:
        from analyst.dhan_ipv4_guard_8510 import ipv4_async_client

        async with ipv4_async_client(timeout=15.0) as client:
            r = await client.get(f"{base}{RENEW_PATH}", headers={**headers, **extra})
            if r.status_code != 200:
                return None
            data = r.json()
            return str(data.get("accessToken") or data.get("token") or "") or None
    except Exception as exc:
        log.warning("RenewToken failed: %s", exc)
        return None


def _totp_refresh() -> Optional[str]:
    try:
        from dhan_client import refresh_token as totp_refresh

        return totp_refresh()
    except Exception as exc:
        log.warning("TOTP token refresh unavailable: %s", type(exc).__name__)
        return None


async def ensure_dhan_token_healthy(backend: Any) -> Dict[str, Any]:
    """
    Validate token via GET /profile; renew or TOTP refresh when near expiry or auth errors.
    Persists via backend.update_credentials when a new token is obtained.
    """
    broker = getattr(backend, "broker", None)
    out: Dict[str, Any] = {"ok": True, "action": "none"}
    if not broker or not broker.is_configured():
        out.update(ok=False, action="not_configured")
        return out

    import os

    tok = os.environ.get("DHAN_ACCESS_TOKEN", "") or getattr(broker, "access_token", "")
    hrs = _hours_to_expiry(tok)
    out["hours_to_expiry"] = hrs

    body, status, raw = await _get_profile(broker)
    need_refresh = _is_auth_failure(status, raw)
    if hrs is not None and hrs <= EXPIRY_WARN_HOURS:
        need_refresh = True
        out["warn"] = f"token expires in {hrs:.1f}h"

    if status == 200 and body and not need_refresh:
        out["action"] = "profile_ok"
        return out

    if need_refresh:
        log.warning("Dhan token unhealthy (HTTP %s) — attempting renewal", status)
        new_tok = await _renew_token(broker)
        source = "RenewToken"
        if not new_tok:
            new_tok = _totp_refresh()
            source = "generateAccessToken"
        if new_tok:
            backend.update_credentials(access_token=new_tok)
            broker.access_token = new_tok
            out.update(ok=True, action=f"refreshed_via_{source}")
            return out
        out.update(ok=False, action="refresh_failed", detail=raw[:200])
    return out


async def dhan_token_health_worker(backend: Any, interval_sec: float = 1800.0) -> None:
    """Startup + every 30 minutes."""
    while True:
        try:
            res = await ensure_dhan_token_healthy(backend)
            if res.get("action") not in ("none", "profile_ok", "not_configured"):
                log.info("Dhan token health: %s", res)
        except Exception as exc:
            log.warning("Dhan token health worker: %s", exc)
        await asyncio.sleep(max(60.0, float(interval_sec)))