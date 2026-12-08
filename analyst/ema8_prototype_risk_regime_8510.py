"""15m EMA8 prototype risk/regime overlay (cutoff, chop-box, BE lock)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from analyst.ema8_prototype_cfg_overlay_8510 import merge_risk_overlay_fields, read_risk_overlay


@dataclass
class ChopBoxTracker:
    session_day: str = ""
    recent: List[Dict[str, float]] = field(default_factory=list)
    cooldown_active: bool = False
    anchor_e8: Optional[float] = None

    def on_session_day(self, day: str) -> None:
        day = str(day or "")
        if day and day != self.session_day:
            self.session_day = day
            self.recent = []
            self.cooldown_active = False
            self.anchor_e8 = None

    def on_trade_closed(self, pnl_pts: float, e8_at_entry: float, *, enabled: bool, range_pts: float) -> None:
        if not enabled:
            self.cooldown_active = False
            self.anchor_e8 = None
            self.recent = []
            return
        if pnl_pts > 0:
            self.cooldown_active = False
            self.anchor_e8 = None
            self.recent = []
            return
        self.recent.append({"pnl": float(pnl_pts), "e8": float(e8_at_entry)})
        if len(self.recent) > 2:
            self.recent = self.recent[-2:]
        if len(self.recent) < 2:
            return
        a, b = self.recent[-2], self.recent[-1]
        if a["pnl"] >= 0 or b["pnl"] >= 0:
            return
        if abs(b["e8"] - a["e8"]) < float(range_pts):
            self.cooldown_active = True
            self.anchor_e8 = b["e8"]

    def blocks_entry(self, current_e8: float, *, enabled: bool, range_pts: float) -> bool:
        if not enabled or not self.cooldown_active or self.anchor_e8 is None:
            return False
        return abs(float(current_e8) - float(self.anchor_e8)) < float(range_pts)


def entry_cutoff_blocks(entry_hm: str, overlay: Dict[str, Any]) -> bool:
    if not bool(overlay.get("cutoff_enabled", False)):
        return False
    cut = str(overlay.get("cutoff_hhmm") or "")[:5]
    if not cut:
        return False
    hm = str(entry_hm or "")[:5]
    if not hm:
        return False
    return hm >= cut


def chop_box_blocks_entry(
    current_e8: float,
    tracker: ChopBoxTracker,
    overlay: Dict[str, Any],
) -> bool:
    return tracker.blocks_entry(
        current_e8,
        enabled=bool(overlay.get("chop_box_cooldown_enabled", False)),
        range_pts=float(overlay.get("chop_box_range_pts") or 15.0),
    )


def effective_stop_spot(
    *,
    is_long: bool,
    entry_spot: float,
    sl_pts: float,
    mfe_pts: float,
    overlay: Dict[str, Any],
) -> float:
    base = round(entry_spot - sl_pts, 2) if is_long else round(entry_spot + sl_pts, 2)
    trig = float(overlay.get("be_lock_trigger_pts") or 0.0)
    off = float(overlay.get("be_lock_offset_pts") or 3.0)
    if trig <= 0 or mfe_pts < trig:
        return base
    be = round(entry_spot + off, 2) if is_long else round(entry_spot - off, 2)
    return max(base, be) if is_long else min(base, be)


def be_lock_exit_hit(
    *,
    is_long: bool,
    entry_spot: float,
    spot_idx: float,
    spot_mfe_pts: float,
    overlay: Dict[str, Any],
) -> bool:
    trig = float(overlay.get("be_lock_trigger_pts") or 0.0)
    if trig <= 0:
        return False
    mfe = max(float(spot_mfe_pts or 0.0), 0.0)
    if is_long:
        mfe = max(mfe, float(spot_idx) - float(entry_spot))
    else:
        mfe = max(mfe, float(entry_spot) - float(spot_idx))
    if mfe < trig:
        return False
    stop = effective_stop_spot(
        is_long=is_long,
        entry_spot=entry_spot,
        sl_pts=40.0,
        mfe_pts=mfe,
        overlay=overlay,
    )
    if is_long:
        return float(spot_idx) <= stop
    return float(spot_idx) >= stop


def apply_proto_entry_risk_filters(
    signals: List[Any],
    *,
    entry_hm: str,
    current_e8: float,
    session_day: str,
    tracker: ChopBoxTracker,
    scanner_cfg: Dict[str, Any],
) -> Tuple[List[Any], List[str]]:
    overlay = read_risk_overlay(scanner_cfg)
    tracker.on_session_day(session_day)
    kept: List[Any] = []
    reasons: List[str] = []
    for sig in signals:
        hm = entry_hm
        e8 = current_e8
        if isinstance(sig, dict):
            hm = str(sig.get("entry_hm") or sig.get("time") or entry_hm)[:8]
            e8 = float(sig.get("dynamic_e8_at_entry") or sig.get("e8") or current_e8)
        elif isinstance(sig, (list, tuple)) and len(sig) >= 6:
            meta = sig[5] if isinstance(sig[5], dict) else {}
            hm = str(meta.get("entry_hm") or entry_hm)[:8]
            e8 = float(meta.get("dynamic_e8_at_entry") or meta.get("e8") or current_e8)
        if entry_cutoff_blocks(hm, overlay):
            reasons.append(f"cutoff@{hm}")
            continue
        if chop_box_blocks_entry(e8, tracker, overlay):
            reasons.append("chop_box_cooldown")
            continue
        kept.append(sig)
    return kept, reasons


def merge_overlay_into_proto_block(proto_block: Dict[str, Any], overlay: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    block = dict(proto_block)
    if overlay:
        merge_risk_overlay_fields(block, overlay)
    return block