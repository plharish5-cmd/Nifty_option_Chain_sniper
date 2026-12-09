"""Live desk wrapper: replay-aligned wick retouch without editing ema8_prototype_8510.py."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Dict, Generator, List, Optional


@contextmanager
def live_intrabar_retouch_overlay(
    cfg: Dict[str, Any],
    session_day: str,
    *,
    audit_events: Optional[List[Dict[str, Any]]] = None,
) -> Generator[None, None, None]:
    """Patch check_retouch for this evaluation only (same semantics as spot replay)."""
    from analyst.ema8_prototype_spot_replay_8510 import instrument_retouch

    ev = audit_events if audit_events is not None else []
    with instrument_retouch(ev, session_day, cfg):
        yield