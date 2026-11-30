"""Live monitor exits for 1HR 8 EMA Prototype — SL / C2C / GTT (not 15m prototype)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

SL_MODE_100 = "100_LESSER"
SL_MODE_NONE = "NONE"

GTT_PCT_CHOICES = (50, 60, 70)

OPT_SL_PTS = 100.0
SPOT_SL_PTS = 100.0
C2C_ARM_PTS = 50.0
C2C_FLOOR_PTS = 4.0
PAPER_LOT_MULT = 3


@dataclass
class Proto1HrExitTick:
    should_close: bool = False
    exit_reason: str = ""
    partial_qty: int = 0
    c2c_armed: bool = False
    spot_mfe_pts: float = 0.0
    partial_step: int = 0
    highest_ltp: float = 0.0


def normalize_sl_mode(cfg: Dict[str, Any]) -> str:
    m = str(cfg.get("sl_mode") or SL_MODE_100).upper()
    return SL_MODE_NONE if m == SL_MODE_NONE else SL_MODE_100


def normalize_gtt_pct(cfg: Dict[str, Any]) -> int:
    try:
        p = int(cfg.get("gtt_target_pct") or 50)
    except (TypeError, ValueError):
        p = 50
    return p if p in GTT_PCT_CHOICES else 50


def proto1hr_lot_multiplier(*, is_paper: bool) -> int:
    return PAPER_LOT_MULT if is_paper else 1


def proto1hr_risk_status_line(cfg: Dict[str, Any]) -> str:
    pct = normalize_gtt_pct(cfg)
    sl = "No SL" if normalize_sl_mode(cfg) == SL_MODE_NONE else "100pt SL"
    return f"Paper: 3 Lots (50%/60%/70% split) · Real: 1 Lot @ {pct}% GTT · +50pt → +4pt C2C · {sl}"


def _spot_favorable_pts(is_long: bool, spot_entry: float, spot_idx: float) -> float:
    if spot_entry <= 0 or spot_idx <= 0:
        return 0.0
    return float(spot_idx - spot_entry) if is_long else float(spot_entry - spot_idx)


def _spot_sl_hit(is_long: bool, spot_entry: float, spot_idx: float, sl_pts: float) -> bool:
    if spot_entry <= 0 or spot_idx <= 0 or sl_pts <= 0:
        return False
    if is_long:
        return spot_idx <= spot_entry - sl_pts
    return spot_idx >= spot_entry + sl_pts


def proto1hr_exit_tick(
    *,
    is_long: bool,
    entry: float,
    ltp: float,
    spot_entry: float,
    spot_idx: float,
    cfg: Dict[str, Any],
    is_paper: bool,
    c2c_armed: bool,
    partial_step: int,
    remaining_qty: int,
    lot_size: int,
    highest_ltp: float,
    spot_mfe_pts: float,
) -> Proto1HrExitTick:
    """Per-tick exit decision. Opposite 1H close and EOD are handled outside this tick."""
    out = Proto1HrExitTick(
        c2c_armed=c2c_armed,
        partial_step=int(partial_step or 0),
        highest_ltp=max(float(highest_ltp or entry), float(ltp)),
        spot_mfe_pts=max(float(spot_mfe_pts or 0.0), _spot_favorable_pts(is_long, spot_entry, spot_idx)),
    )
    if entry <= 0 or ltp <= 0 or remaining_qty <= 0 or lot_size <= 0:
        return out

    opt_fav = out.highest_ltp - entry
    spot_fav_now = _spot_favorable_pts(is_long, spot_entry, spot_idx)
    if opt_fav >= C2C_ARM_PTS or out.spot_mfe_pts >= C2C_ARM_PTS:
        out.c2c_armed = True

    if out.c2c_armed and ltp <= entry + C2C_FLOOR_PTS:
        out.should_close = True
        out.exit_reason = "COST_TO_COST_4PT_EXIT"
        out.partial_qty = remaining_qty
        return out

    if is_paper:
        targets = (
            (0, 1.50, "GTT_PAPER_50PCT_LOT1"),
            (1, 1.60, "GTT_PAPER_60PCT_LOT2"),
            (2, 1.70, "GTT_PAPER_70PCT_LOT3"),
        )
        for step_need, mult, reason in targets:
            if out.partial_step == step_need and ltp >= entry * mult:
                out.partial_qty = min(lot_size, remaining_qty)
                out.partial_step = step_need + 1
                if out.partial_qty >= remaining_qty:
                    out.should_close = True
                    out.exit_reason = reason
                else:
                    out.exit_reason = reason
                return out
    else:
        pct = normalize_gtt_pct(cfg)
        tgt = entry * (1.0 + pct / 100.0)
        if ltp >= tgt:
            out.should_close = True
            out.exit_reason = f"GTT_TARGET_{pct}PCT_HIT"
            out.partial_qty = remaining_qty
            return out

    if normalize_sl_mode(cfg) == SL_MODE_100:
        if ltp <= entry - OPT_SL_PTS:
            out.should_close = True
            out.exit_reason = "OPTION_100PT_SL_HIT"
            out.partial_qty = remaining_qty
            return out
        if _spot_sl_hit(is_long, spot_entry, spot_idx, SPOT_SL_PTS):
            out.should_close = True
            out.exit_reason = "SPOT_100PT_SL_HIT"
            out.partial_qty = remaining_qty
            return out

    return out


def infer_lot_size(position: Dict[str, Any]) -> int:
    qty = int(position.get("remaining_qty") or position.get("qty") or 0)
    lots = int(position.get("lots") or 0)
    if lots > 0 and qty > 0:
        return max(1, qty // max(1, lots))
    if qty >= PAPER_LOT_MULT * 65:
        return qty // PAPER_LOT_MULT
    return max(1, qty)