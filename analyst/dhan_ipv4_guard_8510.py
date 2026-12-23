"""Force IPv4 for Dhan REST/order clients; public IPv4 vs allowlist guard (8510).

Pooled keep-alive (8510 hot paths — Dec 2026 ConnectTimeout root cause):
- ``dhan_spot_rest_fallback_8510.REST_TIMEOUT_SEC`` is **2.5s** (read budget for LTP POST).
  Pooled async defaults: connect **5.0s**, read **8.0s**, write **8.0s**, pool **2.0s**;
  spot fallback passes per-request ``timeout=`` with read=REST_TIMEOUT_SEC.
- Sync pool default read **15.0s** (OI engine / recorder); per-request ``timeout=`` overrides still apply.
- ``httpx.Limits``: max_keepalive_connections=8, max_connections=16, keepalive_expiry=30s.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
import weakref
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

_DH905_MARKERS = ("DH-905", "INVALID IP", "INVALID_IP")

_POOL_LIMITS = httpx.Limits(
    max_keepalive_connections=8,
    max_connections=16,
    keepalive_expiry=30.0,
)

_async_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)
_async_registry_lock = threading.Lock()

_sync_client: Optional[httpx.Client] = None
_sync_lock = threading.Lock()


def _client_is_closed(client: Any) -> bool:
    return bool(getattr(client, "is_closed", False))


def dhan_ipv4_timeout(
    *,
    connect: float = 5.0,
    read: float = 8.0,
    write: Optional[float] = None,
    pool: float = 2.0,
) -> httpx.Timeout:
    w = float(write) if write is not None else float(read)
    return httpx.Timeout(connect=float(connect), read=float(read), write=w, pool=float(pool))


def ipv4_async_client(timeout: float = 10.0) -> httpx.AsyncClient:
    """Async HTTP client bound to IPv4 so dual-stack hosts do not hit Dhan over v6."""
    transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
    return httpx.AsyncClient(timeout=timeout, transport=transport)


def ipv4_sync_client(timeout: float = 10.0) -> httpx.Client:
    transport = httpx.HTTPTransport(local_address="0.0.0.0")
    return httpx.Client(timeout=timeout, transport=transport)


def _new_pooled_async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0", limits=_POOL_LIMITS),
        timeout=dhan_ipv4_timeout(read=8.0),
    )


def _new_pooled_sync_client(*, read_timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(
        transport=httpx.HTTPTransport(local_address="0.0.0.0", limits=_POOL_LIMITS),
        timeout=dhan_ipv4_timeout(read=float(read_timeout)),
    )


def get_pooled_ipv4_async_client() -> httpx.AsyncClient:
    """One reusable IPv4 async client per running event loop (keep-alive to api.dhan.co)."""
    loop = asyncio.get_running_loop()
    with _async_registry_lock:
        client = _async_clients.get(loop)
        if client is None or _client_is_closed(client):
            client = _new_pooled_async_client()
            _async_clients[loop] = client
        return client


def reset_pooled_ipv4_async_client() -> None:
    """Discard pooled async client for this loop (after ConnectTimeout / transport errors)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    with _async_registry_lock:
        client = _async_clients.pop(loop, None)
    if client is None or _client_is_closed(client):
        return

    async def _close() -> None:
        try:
            await client.aclose()
        except Exception:
            pass

    try:
        loop.create_task(_close())
    except RuntimeError:
        pass


def get_pooled_ipv4_sync_client(*, read_timeout: float = 15.0) -> httpx.Client:
    """Process-wide reusable IPv4 sync client (keep-alive)."""
    global _sync_client
    with _sync_lock:
        if _sync_client is None or _client_is_closed(_sync_client):
            _sync_client = _new_pooled_sync_client(read_timeout=read_timeout)
        return _sync_client


def reset_pooled_ipv4_sync_client() -> None:
    global _sync_client
    with _sync_lock:
        client = _sync_client
        _sync_client = None
    if client is not None and not _client_is_closed(client):
        try:
            client.close()
        except Exception:
            pass


def reset_pooled_clients_for_tests() -> None:
    """Test isolation: drop all pooled clients."""
    global _sync_client
    with _async_registry_lock:
        loops_clients = list(_async_clients.items())
        _async_clients.clear()
    for loop, client in loops_clients:
        if client is None or _client_is_closed(client):
            continue
        try:
            if loop.is_running():
                loop.create_task(client.aclose())
            else:
                asyncio.run(client.aclose())
        except Exception:
            pass
    with _sync_lock:
        client = _sync_client
        _sync_client = None
    if client is not None and not _client_is_closed(client):
        try:
            client.close()
        except Exception:
            pass


def _explicit_whitelist(broker: Any) -> str:
    return str(
        getattr(broker, "whitelisted_ip", "")
        or os.environ.get("DHAN_WHITELISTED_IP")
        or ""
    ).strip()


def broker_ip_guard_status(broker: Any, *, current_ipv4: Optional[str] = None) -> Dict[str, Any]:
    """IPv4 allowlist snapshot for health / preflight (no secrets)."""
    from analyst.dhan_whitelist_ips_8510 import (
        allowlist_from_cfg,
        ip_whitelist_enabled,
        match_current_ip,
        parse_public_ipv4,
    )

    curr = parse_public_ipv4(current_ipv4 or broker.get_current_ip())
    wl = _explicit_whitelist(broker)
    cfg = getattr(broker, "cfg", None) or {}
    dhan_cfg = cfg.get("dhan") if isinstance(cfg, dict) else {}
    if not isinstance(dhan_cfg, dict):
        dhan_cfg = {}
    enabled = ip_whitelist_enabled(dhan_cfg)
    allowed = allowlist_from_cfg(dhan_cfg, wl)
    matched, matched_against = match_current_ip(curr, allowlist=allowed, enabled=enabled)
    ip_mismatch = bool(enabled and curr and allowed and not matched)
    ip_matched = matched if (curr and enabled) else (not wl) or matched
    return {
        "current_public_ipv4": curr,
        "current_ip": curr,
        "whitelisted_ipv4": wl or None,
        "whitelisted_ip": wl or None,
        "allowlist_ips": sorted(allowed),
        "ip_whitelist_enabled": enabled,
        "matched_against": matched_against,
        "ip_mismatch": ip_mismatch,
        "ip_matched": ip_matched,
    }


def recent_dh905_rejection(ledger_db: Optional[Path]) -> bool:
    """True if any recent order row shows a DH-905 / invalid IP broker rejection."""
    if not ledger_db or not Path(ledger_db).is_file():
        return False
    try:
        with sqlite3.connect(f"file:{ledger_db}?mode=ro", uri=True, timeout=1) as conn:
            row = conn.execute(
                """
                SELECT 1 FROM orders
                WHERE (
                    UPPER(COALESCE(rejection_reason, '')) LIKE '%DH-905%'
                    OR UPPER(COALESCE(rejection_reason, '')) LIKE '%INVALID IP%'
                )
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        return bool(row)
    except sqlite3.Error:
        return False


def ip_guard_payload(backend: Any) -> Dict[str, Any]:
    guard = broker_ip_guard_status(backend.broker)
    guard["dh905_rejection_recent"] = recent_dh905_rejection(getattr(backend, "ledger_db", None))
    guard["ip_alert_active"] = bool(
        guard.get("ip_mismatch") or guard.get("dh905_rejection_recent")
    )
    return guard