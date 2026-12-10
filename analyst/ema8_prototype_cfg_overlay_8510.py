"""Desk-level defaults for 15m 8 EMA Prototype (does not modify ema8_prototype_8510.py)."""
from __future__ import annotations

from typing import Any, Dict

TRAILING_FIXED_40 = "fixed_40"
TRAILING_EMA_CANDLE = "ema_candle_trail"

RISK_OVERLAY_DEFAULTS: Dict[str, Any] = {
    "cutoff_hhmm": "",
    "cutoff_enabled": False,
    "chop_box_cooldown_enabled": False,
    "chop_box_range_pts": 15.0,
    "be_lock_trigger_pts": 0.0,
    "be_lock_offset_pts": 3.0,
}

STRUCTURAL_OVERLAY_DEFAULTS: Dict[str, Any] = {
    "htf_1h_trend_gate_enabled": True,
    "min_ribbon_sep_pts": 4.0,
}


def read_structural_overlay(scanner_cfg: Dict[str, Any]) -> Dict[str, Any]:
    block = scanner_cfg.get("ema8_prototype") if isinstance(scanner_cfg.get("ema8_prototype"), dict) else {}
    if not isinstance(block, dict):
        block = {}
    out = dict(STRUCTURAL_OVERLAY_DEFAULTS)
    if "htf_1h_trend_gate_enabled" in block:
        out["htf_1h_trend_gate_enabled"] = bool(block["htf_1h_trend_gate_enabled"])
    if "min_ribbon_sep_pts" in block:
        out["min_ribbon_sep_pts"] = float(block["min_ribbon_sep_pts"])
    return out


def merge_risk_overlay_fields(block: Dict[str, Any], updates: Dict[str, Any]) -> None:
    for k in RISK_OVERLAY_DEFAULTS:
        if k in updates:
            block[k] = updates[k]
    if "cutoff_enabled" in updates:
        block["cutoff_enabled"] = bool(updates["cutoff_enabled"])
    if "chop_box_cooldown_enabled" in updates:
        block["chop_box_cooldown_enabled"] = bool(updates["chop_box_cooldown_enabled"])
    if "be_lock_trigger_pts" in updates:
        block["be_lock_trigger_pts"] = float(updates["be_lock_trigger_pts"])
    if "chop_box_range_pts" in updates:
        block["chop_box_range_pts"] = float(updates["chop_box_range_pts"])
    if "be_lock_offset_pts" in updates:
        block["be_lock_offset_pts"] = float(updates["be_lock_offset_pts"])
    if "cutoff_hhmm" in updates:
        block["cutoff_hhmm"] = str(updates["cutoff_hhmm"])[:5]


def read_risk_overlay(scanner_cfg: Dict[str, Any]) -> Dict[str, Any]:
    block = scanner_cfg.get("ema8_prototype") if isinstance(scanner_cfg.get("ema8_prototype"), dict) else {}
    if not isinstance(block, dict):
        block = {}
    out = dict(RISK_OVERLAY_DEFAULTS)
    out.update({k: block[k] for k in RISK_OVERLAY_DEFAULTS if k in block})
    return out


def merge_ema8_prototype_desk_defaults(scanner_cfg: Dict[str, Any]) -> None:
    block = scanner_cfg.setdefault("ema8_prototype", {})
    if not isinstance(block, dict):
        scanner_cfg["ema8_prototype"] = block = {}
    if "arm_mode" not in block:
        block["arm_mode"] = "any_close"
    if "trailing_mode" not in block:
        block["trailing_mode"] = TRAILING_FIXED_40
    if "retouch_requires_away" not in block:
        block["retouch_requires_away"] = False
    for k, v in RISK_OVERLAY_DEFAULTS.items():
        if k not in block:
            block[k] = v
    if "strict_8600_bridge_enforcement" not in block:
        block["strict_8600_bridge_enforcement"] = False
    for k, v in STRUCTURAL_OVERLAY_DEFAULTS.items():
        if k not in block:
            block[k] = v


def normalize_trailing_mode(cfg: Dict[str, Any]) -> str:
    raw = str((cfg or {}).get("trailing_mode") or TRAILING_EMA_CANDLE).lower().replace("-", "_")
    if raw in ("fixed", "fixed_40", "40"):
        return TRAILING_FIXED_40
    return TRAILING_EMA_CANDLE


def candle_trail_enabled(scanner_cfg: Dict[str, Any]) -> bool:
    block = scanner_cfg.get("ema8_prototype") or {}
    return normalize_trailing_mode(block) == TRAILING_EMA_CANDLE