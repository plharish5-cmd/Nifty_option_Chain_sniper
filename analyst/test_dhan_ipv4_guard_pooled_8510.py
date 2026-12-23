"""IPv4 pooled httpx clients — reuse and reset on transport errors."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from analyst.dhan_ipv4_guard_8510 import (
    get_pooled_ipv4_async_client,
    get_pooled_ipv4_sync_client,
    reset_pooled_clients_for_tests,
    reset_pooled_ipv4_async_client,
    reset_pooled_ipv4_sync_client,
)


@pytest.fixture(autouse=True)
def _clean_pools():
    reset_pooled_clients_for_tests()
    yield
    reset_pooled_clients_for_tests()


def test_pooled_sync_client_reused():
    a = get_pooled_ipv4_sync_client()
    b = get_pooled_ipv4_sync_client()
    assert a is b


def test_pooled_sync_reset_yields_fresh_instance():
    first = get_pooled_ipv4_sync_client()
    reset_pooled_ipv4_sync_client()
    second = get_pooled_ipv4_sync_client()
    assert first is not second


def test_pooled_async_client_reused_per_loop():
    seen: list = []

    async def _run():
        c1 = get_pooled_ipv4_async_client()
        c2 = get_pooled_ipv4_async_client()
        seen.append(c1)
        seen.append(c2)

    asyncio.run(_run())
    assert len(seen) == 2
    assert seen[0] is seen[1]


def test_pooled_async_reset_yields_fresh_instance():
    ids: list = []

    async def _run():
        first = get_pooled_ipv4_async_client()
        ids.append(id(first))
        reset_pooled_ipv4_async_client()
        await asyncio.sleep(0.05)
        second = get_pooled_ipv4_async_client()
        ids.append(id(second))

    asyncio.run(_run())
    assert ids[0] != ids[1]


def test_connect_timeout_triggers_sync_pool_reset_like_oi_engine():
    first = get_pooled_ipv4_sync_client()
    first_id = id(first)
    try:
        try:
            raise httpx.ConnectTimeout("simulated")
        except httpx.TransportError:
            reset_pooled_ipv4_sync_client()
        second = get_pooled_ipv4_sync_client()
        assert id(second) != first_id
    finally:
        reset_pooled_clients_for_tests()