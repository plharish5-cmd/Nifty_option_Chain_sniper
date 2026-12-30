"""Downstream entry gate for local PE-CE momentum (outside ema8_prototype_8510)."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

log = logging.getLogger(__name__)

SCOPE_LANES = {
    "prototype_and_stage2": (
        "EMA8_PROTOTYPE",
        "STAGE_2",
        "STAGE_3",
    ),
    "all_lanes": None,
}


def _lane_in_scope(strategy_id: str, scope: str) -> bool:
    sid = str(strategy_id or "").upper()
    allowed = SCOPE_LANES.get(scope)
    if allowed is None:
        return True
    return any(sid.startswith(p) for p in allowed)


def evaluate_pece_entry_gate(
    backend: Any,
    *,
    strategy_id: str,
    side: str,
    opt_state: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    tracker = getattr(backend, "local_pece_momentum", None)
    cfg = {}
    if tracker is not None:
        cfg = getattr(tracker, "gate_cfg", {}) or {}
    else:
        cfg = dict(
            ((getattr(backend, "cfg", {}) or {}).get("scanner") or {}).get("local_pece_momentum") or {}
        )
    mode = str(cfg.get("mode") or "log_only").lower().replace("-", "_")
    scope = str(cfg.get("scope") or "prototype_and_stage2")
    max_age = float(cfg.get("max_age_sec") or 180)
    block_top = bool(cfg.get("block_on_top_warn", False))

    out: Dict[str, Any] = {
        "would_block": False,
        "blocks_trade": False,
        "mode": mode,
        "reason": "",
        "opt_state": opt_state,
        "fut_quadrant": None,
        "stale": False,
    }
    if tracker is None:
        out["reason"] = "PE-CE local unavailable — not blocking"
        return out

    pub = tracker.public_dict(now_ts)
    out["opt_state"] = pub.get("opt_state")
    out["fut_quadrant"] = pub.get("fut_quadrant")
    age = pub.get("age_seconds")
    if age is None or float(age) > max_age:
        out["stale"] = True
        out["reason"] = "PE-CE local stale — not blocking"
        log.info(out["reason"])
        return out

    if not _lane_in_scope(strategy_id, scope):
        out["reason"] = "PE-CE gate out of scope for lane"
        return out

    buy_g = str(pub.get("buy_gate") or "ALLOW").upper()
    sell_g = str(pub.get("sell_gate") or "ALLOW").upper()
    state = str(pub.get("opt_state") or "")
    reason = str(pub.get("reason") or "")
    side_u = str(side or "").upper()

    would = False
    if mode == "block_opposite":
        if side_u in ("BUY", "LONG") and buy_g == "BLOCK":
            would = True
        if side_u in ("SELL", "SHORT") and sell_g == "BLOCK":
            would = True
        if block_top and state in ("PUT_EXHAUSTION_TOP_WARN", "CALL_COVER_MASK_FAKE_BULL") and side_u in ("BUY", "LONG"):
            would = True
    elif mode == "warn_only":
        out["reason"] = f"PE-CE warn: {state} | {reason}"
        return out

    out["would_block"] = would
    out["blocks_trade"] = would if mode == "block_opposite" else False
    if would:
        out["reason"] = f"PE-CE {state} blocks {side_u}: {reason}"
    else:
        out["reason"] = reason or f"PE-CE {state} — log_only" if mode == "log_only" else reason
    if mode == "log_only":
        out["blocks_trade"] = False
        if not out["reason"]:
            out["reason"] = f"PE-CE {state} (log only)"
    return out


def record_pece_gate_audit(backend: Any, gate: Dict[str, Any], strategy_id: str, side: str) -> None:
    try:
        from analyst.decision_audit_8510 import record

        text = (
            f"PE-CE local gate | would_block={gate.get('would_block')} blocks_trade={gate.get('blocks_trade')} "
            f"opt_state={gate.get('opt_state')} fut_quadrant={gate.get('fut_quadrant')} | {gate.get('reason')}"
        )
        record(
            backend,
            {"strategy_id": strategy_id, "direction": side},
            "STATE",
            text,
            lane="prototype",
            state={"local_pece_momentum": gate, "extra": {"local_pece_momentum": gate}},
        )
    except Exception:
        pass