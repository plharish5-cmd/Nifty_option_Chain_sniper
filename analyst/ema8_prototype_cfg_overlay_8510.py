"""Desk-level defaults for 15m 8 EMA Prototype (does not modify ema8_prototype_8510.py)."""
from __future__ import annotations

from typing import Any, Dict

TRAILING_FIXED_40 = "fixed_40"
TRAILING_EMA_CANDLE = "ema_candle_trail"


def merge_ema8_prototype_desk_defaults(scanner_cfg: Dict[str, Any]) -> None:
    block = scanner_cfg.setdefault("ema8_prototype", {})
    if not isinstance(block, dict):
        scanner_cfg["ema8_prototype"] = block = {}
    if "arm_mode" not in block:
        block["arm_mode"] = "any_close"
    if "trailing_mode" not in block:
        block["trailing_mode"] = TRAILING_EMA_CANDLE


def normalize_trailing_mode(cfg: Dict[str, Any]) -> str:
    raw = str((cfg or {}).get("trailing_mode") or TRAILING_EMA_CANDLE).lower().replace("-", "_")
    if raw in ("fixed", "fixed_40", "40"):
        return TRAILING_FIXED_40
    return TRAILING_EMA_CANDLE


def candle_trail_enabled(scanner_cfg: Dict[str, Any]) -> bool:
    block = scanner_cfg.get("ema8_prototype") or {}
    return normalize_trailing_mode(block) == TRAILING_EMA_CANDLE