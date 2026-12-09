"""Fail-open 8600 bridge when offline unless strict enforcement is enabled."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

log = logging.getLogger("desk8600_bridge_failopen_8510")


def strict_8600_bridge_enforcement(scanner_cfg: Optional[Dict[str, Any]]) -> bool:
    block = (scanner_cfg or {}).get("ema8_prototype")
    if isinstance(block, dict) and "strict_8600_bridge_enforcement" in block:
        return bool(block.get("strict_8600_bridge_enforcement"))
    desk = (scanner_cfg or {}).get("desk8600_board")
    if isinstance(desk, dict) and "strict_bridge_enforcement" in desk:
        return bool(desk.get("strict_bridge_enforcement"))
    return False


def _synced_live_sources(sources: Any) -> int:
    n = 0
    if isinstance(sources, dict):
        iterable = sources.values()
    else:
        iterable = sources or []
    for src in iterable:
        if not isinstance(src, dict):
            continue
        fs = str(src.get("feed_state") or "").upper()
        sts = str(src.get("source_ts") or "").strip().lower()
        if fs == "LIVE" and sts not in ("", "n/a", "none"):
            n += 1
    return n


def prototype_desk8600_sources(
    board: Dict[str, Any],
    scanner_cfg: Optional[Dict[str, Any]],
) -> Any:
    """
    Return sources for evaluate_ema8_prototype_intrabar, or None to skip lane gating (fail-open).
    """
    if strict_8600_bridge_enforcement(scanner_cfg):
        return board.get("sources")
    enabled = bool(board.get("enabled", True))
    sources = board.get("sources")
    live_n = _synced_live_sources(sources)
    if not enabled or live_n == 0:
        log.info(
            "BRIDGE_OFFLINE_BYPASS enabled=%s synced_sources=%d — prototype 8600 lane gating skipped",
            enabled,
            live_n,
        )
        return None
    return sources


def apply_execution_lane_gating_failopen(
    backend: Any,
    sig: Dict[str, Any],
    board: Dict[str, Any],
) -> bool:
    """Like apply_execution_lane_gating but bypasses when bridge has no live synced sources."""
    if not strict_8600_bridge_enforcement(getattr(backend, "scanner_cfg", None)):
        if _synced_live_sources(board.get("sources")) == 0:
            log.info("BRIDGE_OFFLINE_BYPASS — execution lane gating skipped for %s", sig.get("strategy_id"))
            return False
    from analyst.desk8600_lane_gating_8510 import apply_execution_lane_gating

    return apply_execution_lane_gating(backend, sig, board)