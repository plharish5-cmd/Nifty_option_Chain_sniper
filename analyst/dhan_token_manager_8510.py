"""Dhan access-token health check and auto-renewal for 8510 live desk."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

log = logging.getLogger("dhan_token_manager_8510")
IST = ZoneInfo("Asia/Kolkata")

PROFILE_PATH = "/profile"
RENEW_PATH = "/RenewToken"
EXPIRY_WARN_HOURS = 4.0
AUTH_HTTP = (401, 807, 809)
AUTH_MARKERS = ("401", "807", "809", "DH-901", "DH901", "INVALID_TOKEN", "TOKEN")

_TOKEN_VALIDITY_FMTS = (
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)


async def _get_profile(broker: Any) -> Tuple[Optional[Dict[str, Any]], int, str]:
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


def _profile_data(body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(body, dict):
        return {}
    inner = body.get("data")
    if isinstance(inner, dict):
        return inner
    return body


def hours_until_token_validity(body: Optional[Dict[str, Any]]) -> Optional[float]:
    """Parse DhanHQ profile tokenValidity (IST) or ISO; hours until expiry."""
    payload = _profile_data(body)
    raw = payload.get("tokenValidity") or payload.get("token_validity") or payload.get("dataValidity")
    if raw is None or str(raw).strip() in ("", "--", "n/a", "none"):
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        try:
            exp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            return (exp.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds() / 3600.0
        except (TypeError, ValueError):
            pass
    if "T" in text:
        try:
            exp = datetime.fromisoformat(text)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=IST)
            return (exp.astimezone(IST) - datetime.now(IST)).total_seconds() / 3600.0
        except (TypeError, ValueError):
            pass
    for fmt in _TOKEN_VALIDITY_FMTS:
        try:
            exp = datetime.strptime(text, fmt).replace(tzinfo=IST)
            return (exp - datetime.now(IST)).total_seconds() / 3600.0
        except ValueError:
            continue
    return None


def _hours_to_expiry_jwt(token: str) -> Optional[float]:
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
    if status in AUTH_HTTP:
        return True
    up = (body_text or "").upper()
    return any(x in up for x in AUTH_MARKERS)


def _persist_access_token(backend: Any, new_tok: str) -> None:
    """Persist rotated token to .env, config, and live broker headers."""
    if hasattr(backend, "update_credentials") and callable(getattr(backend, "update_credentials")):
        backend.update_credentials(access_token=new_tok)
        return
    broker = getattr(backend, "broker", None)
    if broker is not None and callable(getattr(broker, "update_credentials", None)):
        broker.update_credentials(access_token=new_tok)
        if hasattr(backend, "cfg") and getattr(broker, "cfg", None) is not None:
            backend.cfg = broker.cfg
        return
    raise AttributeError("No credential persistence path on backend")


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
            if isinstance(data, dict):
                inner = data.get("data") if isinstance(data.get("data"), dict) else data
                return str(
                    inner.get("accessToken")
                    or inner.get("token")
                    or data.get("accessToken")
                    or data.get("token")
                    or ""
                ) or None
            return None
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
    Validate token via GET /profile; renew when <=4h remain or on auth errors.
    HTTP 200 with >4h validity (or unparseable validity on 200) is treated healthy.
    """
    broker = getattr(backend, "broker", None)
    out: Dict[str, Any] = {"ok": True, "action": "none"}
    if not broker or not broker.is_configured():
        out.update(ok=False, action="not_configured")
        return out

    import os

    tok = os.environ.get("DHAN_ACCESS_TOKEN", "") or getattr(broker, "access_token", "")

    body, status, raw = await _get_profile(broker)
    profile_hrs = hours_until_token_validity(body) if status == 200 else None
    jwt_hrs = _hours_to_expiry_jwt(tok)
    out["hours_to_expiry"] = profile_hrs if profile_hrs is not None else jwt_hrs
    out["profile_hours_to_expiry"] = profile_hrs
    out["jwt_hours_to_expiry"] = jwt_hrs

    pdata = _profile_data(body)
    out["data_plan"] = pdata.get("dataPlan")
    out["active_segment"] = pdata.get("activeSegment")

    need_refresh = False

    if status == 200:
        # On HTTP 200, never use JWT exp alone to force RenewToken — trust profile or fail-open.
        hours = profile_hrs
        if hours is None:
            log.debug(
                "Dhan profile HTTP 200 — tokenValidity unparseable; treating token as healthy (no RenewToken)"
            )
            out["action"] = "profile_ok"
            return out
        if hours > EXPIRY_WARN_HOURS:
            out["action"] = "profile_ok"
            return out
        if hours > 0:
            need_refresh = True
            out["warn"] = f"token expires in {hours:.1f}h (<= {EXPIRY_WARN_HOURS}h)"
        else:
            need_refresh = True
            out["warn"] = "token expired per profile/JWT"
    elif _is_auth_failure(status, raw):
        need_refresh = True
        hours = profile_hrs if profile_hrs is not None else jwt_hrs
        out["warn"] = f"profile auth failure HTTP {status}"
    else:
        hours = profile_hrs if profile_hrs is not None else jwt_hrs
        out["warn"] = f"unexpected profile HTTP {status}"
        if hours is not None and hours <= EXPIRY_WARN_HOURS:
            need_refresh = True

    if not need_refresh:
        out["action"] = "profile_ok" if status == 200 else "none"
        return out

    log.warning("Dhan token renewal required (HTTP %s, hours=%s)", status, hours)
    new_tok = await _renew_token(broker)
    source = "RenewToken"
    if not new_tok:
        new_tok = _totp_refresh()
        source = "generateAccessToken"
    if new_tok:
        _persist_access_token(backend, new_tok)
        out.update(ok=True, action=f"refreshed_via_{source}")
        return out
    out.update(ok=False, action="refresh_failed", detail=(raw or "")[:200])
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