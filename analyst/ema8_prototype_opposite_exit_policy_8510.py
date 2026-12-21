"""15m EMA8 Prototype: opt-in hold-through opposite 8-EMA close (caller layer; not ema8_prototype_8510)."""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

ALLOWED_PROTOTYPE_SL_PTS = (20.0, 40.0)
_HOLD_LOG_INTERVAL_SEC = 90.0


def _coerce_bool(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("true", "1", "on", "yes")


def exit_on_opposite_8ema_close_enabled(cfg: Optional[Dict[str, Any]]) -> bool:
    """Default True when unset — preserves legacy exit-on-opposite behavior."""
    if not isinstance(cfg, dict):
        return True
    block = cfg.get("ema8_prototype") if isinstance(cfg.get("ema8_prototype"), dict) else cfg
    if not isinstance(block, dict):
        return True
    if "exit_on_opposite_8ema_close" not in block:
        return True
    return _coerce_bool(block.get("exit_on_opposite_8ema_close"), default=True)


def prototype_lane_cfg(scanner_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Merged prototype cfg including desk-only exit policy fields."""
    from analyst.ema8_prototype_8510 import load_ema8_prototype_cfg

    c = dict(load_ema8_prototype_cfg(scanner_cfg))
    block = scanner_cfg.get("ema8_prototype") if isinstance(scanner_cfg.get("ema8_prototype"), dict) else {}
    if isinstance(block, dict):
        c["exit_on_opposite_8ema_close"] = exit_on_opposite_8ema_close_enabled(scanner_cfg)
        if "sl_pts" in block:
            try:
                c["sl_pts"] = float(block["sl_pts"])
            except (TypeError, ValueError):
                pass
    else:
        c["exit_on_opposite_8ema_close"] = True
    return c


def normalize_sl_pts_for_save(value: Any) -> float:
    try:
        fv = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("sl_pts must be a number (20 or 40)") from exc
    if fv not in ALLOWED_PROTOTYPE_SL_PTS:
        raise ValueError("sl_pts must be 20 or 40")
    return fv


def normalize_exit_on_opposite_for_save(value: Any) -> bool:
    return _coerce_bool(value, default=True)


def is_opposite_8ema_square_off(action: Dict[str, Any]) -> bool:
    if str(action.get("type") or "").upper() != "SQUARE_OFF":
        return False
    reason = str(action.get("reason") or "").upper()
    return "OPPOSITE" in reason and "8EMA" in reason.replace("_", "")


def opposite_close_exit_enabled_in_lane_cfg(cfg: Dict[str, Any]) -> bool:
    if not isinstance(cfg, dict):
        return True
    if "exit_on_opposite_8ema_close" not in cfg:
        return True
    return _coerce_bool(cfg.get("exit_on_opposite_8ema_close"), default=True)


def should_suppress_opposite_square_off(reason: str, cfg: Dict[str, Any]) -> bool:
    if opposite_close_exit_enabled_in_lane_cfg(cfg):
        return False
    r = str(reason or "").upper()
    return "OPPOSITE" in r and ("8EMA" in r.replace("_", "") or "EMA_CLOSE" in r)


@dataclass
class PrototypeEvalSnapshot:
    open_pos: Optional[Dict[str, Any]]
    arm: Optional[Dict[str, Any]]
    sl_blocked_side: Optional[str]
    consumed_cross_ts: Any = None
    last_exit_reason: Optional[str] = None


def snapshot_prototype_eval_state(proto_state: Dict[str, Any]) -> PrototypeEvalSnapshot:
    st = proto_state if isinstance(proto_state, dict) else {}
    return PrototypeEvalSnapshot(
        open_pos=copy.deepcopy(st.get("open")) if st.get("open") else None,
        arm=copy.deepcopy(st.get("arm")) if st.get("arm") else None,
        sl_blocked_side=st.get("sl_blocked_side"),
        consumed_cross_ts=st.get("consumed_cross_ts"),
        last_exit_reason=st.get("last_exit_reason"),
    )


def _strip_flip_arm_actions(actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for act in actions or []:
        if not isinstance(act, dict):
            continue
        t = str(act.get("type") or "").upper()
        if t in ("ARM", "FLIP", "ARM_BLOCKED"):
            continue
        if is_opposite_8ema_square_off(act):
            continue
        out.append(act)
    return out


def _holding_status_note(cfg: Dict[str, Any]) -> str:
    sl = float(cfg.get("sl_pts") or 40.0)
    tgt = float(cfg.get("target_pts") or 40.0)
    return f"HOLDING_FIXED_SL — opposite 8-EMA close exit disabled (SL {sl:g} / TGT {tgt:g})"


def apply_hold_fixed_sl_after_evaluate(
    scanner_cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    proto_st: Dict[str, Any],
    proto_sigs: List[Dict[str, Any]],
    snap: PrototypeEvalSnapshot,
    *,
    backend: Any = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Undo evaluator opposite-close + flip when exit_on_opposite_8ema_close is False."""
    cfg = prototype_lane_cfg(scanner_cfg)
    if opposite_close_exit_enabled_in_lane_cfg(cfg):
        return proto_sigs, proto_st
    if not snap.open_pos:
        return proto_sigs, proto_st

    actions = list(proto_st.get("actions") or [])
    had_opp = any(is_opposite_8ema_square_off(a) for a in actions)
    open_lost = proto_state.get("open") is None
    if not had_opp and not open_lost:
        return proto_sigs, proto_st

    proto_state["open"] = copy.deepcopy(snap.open_pos)
    if snap.arm is not None:
        proto_state["arm"] = copy.deepcopy(snap.arm)
    else:
        proto_state.pop("arm", None)
    if snap.sl_blocked_side is not None:
        proto_state["sl_blocked_side"] = snap.sl_blocked_side
    else:
        proto_state.pop("sl_blocked_side", None)
    proto_state["consumed_cross_ts"] = snap.consumed_cross_ts
    if snap.last_exit_reason:
        proto_state["last_exit_reason"] = snap.last_exit_reason
    else:
        proto_state.pop("last_exit_reason", None)

    filtered_actions = _strip_flip_arm_actions(actions)
    proto_st["actions"] = filtered_actions

    hold_dir = str(snap.open_pos.get("direction") or "").upper()
    filtered_sigs: List[Dict[str, Any]] = []
    for sig in proto_sigs or []:
        if not isinstance(sig, dict):
            continue
        d = str(sig.get("direction") or "").upper()
        if hold_dir and d and d != hold_dir:
            continue
        filtered_sigs.append(sig)

    note = _holding_status_note(cfg)
    proto_st["state"] = "IN_TRADE"
    proto_st["phase"] = "HOLDING_FIXED_SL"
    proto_st["armed"] = False
    proto_st["block_reason"] = note
    proto_st.pop("last_exit_reason", None)

    if backend is not None and (had_opp or open_lost):
        _log_suppressed_opposite_close(backend, note, hold_dir, cfg)

    return filtered_sigs, proto_st


def _log_suppressed_opposite_close(backend: Any, note: str, direction: str, cfg: Dict[str, Any]) -> None:
    seen = backend.__dict__.setdefault("_proto_opp_exit_suppress_log", {})
    key = f"{direction}|{cfg.get('sl_pts')}|{cfg.get('target_pts')}"
    now = time.monotonic()
    if now - float(seen.get(key, -1e20)) < _HOLD_LOG_INTERVAL_SEC:
        return
    seen[key] = now
    log_fn = getattr(backend, "log_ema8_prototype_event", None)
    if callable(log_fn):
        try:
            log_fn(
                event="HOLDING_FIXED_SL",
                direction=direction,
                reason=note,
            )
        except Exception:
            pass
    try:
        from analyst.decision_audit_8510 import record

        record(
            backend,
            {"strategy_id": "EMA8_PROTOTYPE", "direction": direction},
            "STATE",
            note,
            lane="prototype",
        )
    except Exception:
        pass


def filter_prototype_actions_for_policy(
    actions: List[Dict[str, Any]], scanner_cfg: Dict[str, Any]
) -> List[Dict[str, Any]]:
    cfg = prototype_lane_cfg(scanner_cfg)
    if exit_on_opposite_8ema_close_enabled(cfg):
        return list(actions or [])
    return _strip_flip_arm_actions(list(actions or []))