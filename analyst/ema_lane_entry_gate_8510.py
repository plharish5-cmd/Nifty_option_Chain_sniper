"""Per-lane entry gates for Prototype vs Reversal — isolated from other desk strategies."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

from analyst.ema_lane_lock_8510 import (
    LANE_PROTOTYPE,
    LANE_PROTOTYPE_1HR,
    LANE_REVERSAL,
    _lane_holders,
    lane_lock_blocks_entry,
    release_lane_lock,
    try_acquire_lane_lock,
)


def _normalize_hhmm(raw: Any, default: str) -> str:
    s = str(raw or default).strip()[:5]
    parts = s.split(":")
    if len(parts) != 2:
        return default
    try:
        h, m = int(parts[0]), int(parts[1])
        return f"{h:02d}:{m:02d}"
    except (TypeError, ValueError):
        return default


def prototype_late_entry_blocked(
    scanner_cfg: Optional[Dict[str, Any]],
    strategy_id: str,
    now: Optional[datetime] = None,
) -> tuple[bool, str]:
    """Block new prototype entries near EOD; exits and non-prototype ids are unaffected."""
    sid = str(strategy_id or "").upper()
    scfg = scanner_cfg if isinstance(scanner_cfg, dict) else {}
    dt = now or datetime.now(IST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    now_hm = dt.strftime("%H:%M")

    if sid.startswith("EMA8_PROTOTYPE_1HR"):
        from analyst.ema8_prototype_1hr_8510 import load_ema8_prototype_1hr_cfg

        cfg = load_ema8_prototype_1hr_cfg(scfg)
        cutoff = _normalize_hhmm(cfg.get("last_entry_hhmm"), "14:30")
        label = "1HR Prototype"
    elif sid.startswith("EMA8_PROTOTYPE"):
        from analyst.ema8_prototype_8510 import load_ema8_prototype_cfg

        cfg = load_ema8_prototype_cfg(scfg)
        cutoff = _normalize_hhmm(cfg.get("last_entry_hhmm"), "15:00")
        label = "15m Prototype"
    else:
        return False, ""

    if now_hm >= cutoff:
        return True, f"NO TRADE — Past {cutoff} IST late-entry cutoff for {label}"
    return False, ""


def ema_lane_for_strategy(strategy_id: str) -> Optional[str]:
    sid = str(strategy_id or "").upper()
    if sid.startswith("CROSSOVER"):
        return LANE_REVERSAL
    if sid.startswith("EMA8_PROTOTYPE_1HR"):
        return LANE_PROTOTYPE_1HR
    if sid.startswith("EMA8_PROTOTYPE"):
        return LANE_PROTOTYPE
    return None


def position_matches_ema_lane(position: Dict[str, Any], lane: str) -> bool:
    sid = str(position.get("strategy_id") or "").upper()
    lane_u = str(lane or "").upper()
    if lane_u == LANE_PROTOTYPE_1HR:
        return sid.startswith("EMA8_PROTOTYPE_1HR")
    if lane_u == LANE_PROTOTYPE:
        return sid.startswith("EMA8_PROTOTYPE") and not sid.startswith("EMA8_PROTOTYPE_1HR")
    if lane_u == LANE_REVERSAL:
        return sid.startswith("CROSSOVER")
    return False


def count_open_positions_for_lane(positions: List[Dict[str, Any]], lane: str) -> int:
    return sum(1 for p in positions if position_matches_ema_lane(p, lane))


def open_position_count_for_strategy(
    positions: List[Dict[str, Any]],
    strategy_id: str,
) -> int:
    lane = ema_lane_for_strategy(strategy_id)
    if not lane:
        return 0
    return count_open_positions_for_lane(positions, lane)


def try_reserve_lane_for_signal(
    lock: Dict[str, Any],
    strategy_id: str,
    *,
    open_position_count: int,
    note: str = "",
) -> Tuple[bool, str]:
    """Reserve lock before order placement. False = stand down (no second entry in this lane)."""
    lane = ema_lane_for_strategy(strategy_id)
    if not lane:
        return True, ""
    lane_u = lane.upper()
    holders = _lane_holders(lock)
    if holders.get(lane_u) and open_position_count == 0:
        return False, "Lane reservation in progress — no second entry"
    blocked, why = lane_lock_blocks_entry(lock, lane, open_position_count=open_position_count)
    if blocked:
        return False, why
    if not try_acquire_lane_lock(lock, lane, note=note):
        return False, f"Lane reservation in progress — no second entry"
    return True, ""


def release_lane_reservation(lock: Dict[str, Any], strategy_id: str) -> None:
    lane = ema_lane_for_strategy(strategy_id)
    if lane:
        release_lane_lock(lock, lane)


def contract_duplicate_scope(strategy_id: str) -> str:
    """Positions with different scopes may share the same option symbol (e.g. 15m vs 1H prototype)."""
    sid = str(strategy_id or "").upper()
    if sid.startswith("EMA8_PROTOTYPE_1HR"):
        return "EMA8_PROTOTYPE_1HR"
    if sid.startswith("EMA8_PROTOTYPE"):
        return "EMA8_PROTOTYPE"
    if sid.startswith("CROSSOVER"):
        return "CROSSOVER"
    if sid.startswith("STAGE_2"):
        return "STAGE_2"
    if sid.startswith("STAGE_3"):
        return "STAGE_3"
    return sid or "UNKNOWN"


def execution_book_for_position(position: Dict[str, Any]) -> str:
    """PAPER vs LIVE book — paper rows must not block live entries on the same strike."""
    if int(position.get("live_filled") or 0) == 1:
        return "LIVE"
    mode = str(position.get("mode") or "").upper()
    if mode == "ALGO_LIVE_ONLY" and int(position.get("live_fill_qty") or 0) > 0:
        return "LIVE"
    return "PAPER"


def identical_contract_open_blocks(
    backend: Any,
    symbol: str,
    strategy_id: str,
    open_positions: List[Dict[str, Any]],
) -> Tuple[bool, str]:
    """True when an open row in the same book and lane scope already holds this contract."""
    from analyst.lane_live_routing_8510 import order_will_be_paper

    new_book = "PAPER" if order_will_be_paper(backend, strategy_id) else "LIVE"
    new_scope = contract_duplicate_scope(strategy_id)
    sym = str(symbol or "")
    for pos in open_positions:
        if str(pos.get("symbol") or "") != sym:
            continue
        if str(pos.get("status") or "").upper() != "OPEN":
            continue
        if execution_book_for_position(pos) != new_book:
            continue
        if contract_duplicate_scope(str(pos.get("strategy_id") or "")) != new_scope:
            continue
        return True, "Identical contract position already open"
    return False, ""


PROTOTYPE_SIGNAL_COOLDOWN_SEC = 30.0


def signal_cooldown_seconds(scanner_cfg: Optional[Dict[str, Any]], strategy_id: str) -> float:
    sid = str(strategy_id or "").upper()
    if sid.startswith("EMA8_PROTOTYPE"):
        return PROTOTYPE_SIGNAL_COOLDOWN_SEC
    cool_min = float((scanner_cfg or {}).get("signal_cooldown_5m_min", 5.0))
    return max(0.0, cool_min) * 60.0


def stamp_signal_cooldown_on_exit(backend: Any, strategy_id: str) -> None:
    """Re-touch window starts at exit for Prototype lanes (30s, not the global 5m entry stamp)."""
    sid = str(strategy_id or "").upper()
    if not sid.startswith("EMA8_PROTOTYPE"):
        return
    cds = getattr(backend, "strategy_cooldowns", None)
    if isinstance(cds, dict):
        import time

        cds[sid] = time.time()


def filter_signals_one_ema_trade(
    signals: List[Dict[str, Any]],
    lock: Dict[str, Any],
    *,
    open_position_count: int = 0,
    active_positions: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """At most one CROSSOVER and one EMA8_PROTOTYPE signal per batch (per lane)."""
    positions = list(active_positions or [])
    proto_open = count_open_positions_for_lane(positions, LANE_PROTOTYPE)
    proto1_open = count_open_positions_for_lane(positions, LANE_PROTOTYPE_1HR)
    rev_open = count_open_positions_for_lane(positions, LANE_REVERSAL)
    _ = open_position_count  # legacy kwarg; use active_positions for lane-scoped counts

    holders = _lane_holders(lock or {})
    proto_taken = proto_open > 0 or bool(holders.get(LANE_PROTOTYPE))
    proto1_taken = proto1_open > 0 or bool(holders.get(LANE_PROTOTYPE_1HR))
    rev_taken = rev_open > 0 or bool(holders.get(LANE_REVERSAL))
    out: List[Dict[str, Any]] = []
    for sig in signals:
        sid = str(sig.get("strategy_id") or "").upper()
        lane = ema_lane_for_strategy(sid)
        if not lane:
            out.append(sig)
            continue
        if lane == LANE_PROTOTYPE_1HR:
            if proto1_taken:
                continue
            out.append(sig)
            proto1_taken = True
            continue
        if lane == LANE_PROTOTYPE:
            if proto_taken:
                continue
            out.append(sig)
            proto_taken = True
            continue
        if lane == LANE_REVERSAL:
            if rev_taken:
                continue
            out.append(sig)
            rev_taken = True
    return out