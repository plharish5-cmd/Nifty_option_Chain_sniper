"""Live 15m EMA8 prototype structural entry gate (config 4: 1H + ribbon >= 4 pts)."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

log = logging.getLogger("ema8_prototype_live_structural_8510")
IST = ZoneInfo("Asia/Kolkata")


def get_session_structural_ctx(backend: Any, session_day: Optional[str] = None):
    from analyst.ema8_prototype_structural_ablation_8510 import SessionStructuralContext

    day = session_day or datetime.now(IST).strftime("%Y-%m-%d")
    cache = backend.__dict__.setdefault("_live_structural_ctx_cache", {})
    if cache.get("day") == day and cache.get("ctx") is not None:
        return cache["ctx"]
    ctx = SessionStructuralContext.build(getattr(backend, "market_db", None), day)
    backend._live_structural_ctx_cache = {"day": day, "ctx": ctx}
    return ctx


def live_15m_bar_at_entry(ctx: Any, entry_open_ts: int) -> Optional[Dict[str, Any]]:
    for b in ctx.bars or []:
        if int(b.get("ts") or 0) == int(entry_open_ts):
            return b
    if ctx.df_15m is not None and not ctx.df_15m.empty:
        df = ctx.df_15m
        row = df.loc[df["ts"] == int(entry_open_ts)]
        if not row.empty:
            r = row.iloc[-1]
            return {
                "ts": int(r["ts"]),
                "e4": float(r.get("e4", 0)),
                "e8": float(r.get("e8", 0)),
                "close": float(r.get("close", 0)),
            }
        last = df.iloc[-1]
        return {
            "ts": int(last["ts"]),
            "e4": float(last.get("e4", 0)),
            "e8": float(last.get("e8", 0)),
            "close": float(last.get("close", 0)),
        }
    return None


def check_live_structural_entry(
    backend: Any,
    sig: Dict[str, Any],
) -> Tuple[bool, str, str]:
    """
    Returns (allowed, reason_code, detail).
    reason_code is SKIPPED:HTF_1H_GATE or SKIPPED:RIBBON_SEP when blocked.
    """
    sid = str(sig.get("strategy_id") or "").upper()
    if not sid.startswith("EMA8_PROTOTYPE") or sid.startswith("EMA8_PROTOTYPE_1HR"):
        return True, "", ""

    from analyst.ema8_prototype_cfg_overlay_8510 import read_structural_overlay

    ov = read_structural_overlay(getattr(backend, "scanner_cfg", {}) or {})
    htf_on = bool(ov.get("htf_1h_trend_gate_enabled"))
    min_rib = float(ov.get("min_ribbon_sep_pts") or 0.0)
    if not htf_on and min_rib <= 0:
        return True, "", ""

    is_long = str(sig.get("direction") or "").upper() in ("LONG", "CE", "BUY_CE")
    try:
        from analyst.ema8_prototype_8510 import current_nse_15m_open_ts

        entry_open_ts = int(sig.get("entry_bar_open_ts") or current_nse_15m_open_ts(datetime.now(IST)))
    except Exception:
        entry_open_ts = int(sig.get("entry_bar_open_ts") or 0)

    try:
        ctx = get_session_structural_ctx(backend)
    except Exception as exc:
        log.debug("structural ctx build skipped: %s", type(exc).__name__)
        return True, "", ""

    bar = live_15m_bar_at_entry(ctx, entry_open_ts)
    if not bar:
        return True, "", ""

    from analyst.ema8_prototype_structural_ablation_8510 import (
        StructuralSpec,
        structural_entry_allowed,
    )

    spec = StructuralSpec(
        4,
        "(4) HTF + Ribbon >= 4.0",
        htf_1h_gate=htf_on,
        ribbon_min_pts=min_rib if min_rib > 0 else 0.0,
    )
    if structural_entry_allowed(
        spec,
        is_long=is_long,
        bar=bar,
        ctx=ctx,
        session_losses=0,
    ):
        return True, "", ""

    if min_rib > 0:
        sep = abs(float(bar.get("e4") or 0) - float(bar.get("e8") or 0))
        if sep < min_rib:
            return (
                False,
                "SKIPPED:RIBBON_SEP",
                f"|15m 4 EMA − 8 EMA| = {sep:.2f} < {min_rib:.1f} pts",
            )

    if htf_on:
        h1 = ctx.last_closed_1h_before(entry_open_ts)
        if not h1:
            return False, "SKIPPED:HTF_1H_GATE", "no closed 1H bar before entry"
        c, e4, e8 = float(h1["close"]), float(h1["e4"]), float(h1["e8"])
        if is_long:
            if not (c > e8 and e4 > e8):
                return (
                    False,
                    "SKIPPED:HTF_1H_GATE",
                    f"CE blocked: 1H close {c:.1f} / 4EMA {e4:.1f} / 8EMA {e8:.1f}",
                )
        elif not (c < e8 and e4 < e8):
            return (
                False,
                "SKIPPED:HTF_1H_GATE",
                f"PE blocked: 1H close {c:.1f} / 4EMA {e4:.1f} / 8EMA {e8:.1f}",
            )

    return False, "SKIPPED:HTF_1H_GATE", "structural filter blocked entry"


def structural_spec_for_replay(body: Dict[str, Any]) -> Optional[Any]:
    """Build ablation StructuralSpec from replay/live overlay flags."""
    from analyst.ema8_prototype_cfg_overlay_8510 import read_structural_overlay
    from analyst.ema8_prototype_structural_ablation_8510 import StructuralSpec

    if not body or not any(
        k in body for k in ("htf_1h_trend_gate_enabled", "min_ribbon_sep_pts")
    ):
        return None

    ov = read_structural_overlay({"ema8_prototype": body or {}})
    if not ov.get("htf_1h_trend_gate_enabled") and float(ov.get("min_ribbon_sep_pts") or 0) <= 0:
        return None
    return StructuralSpec(
        4,
        "(4) HTF + Ribbon >= 4.0",
        htf_1h_gate=bool(ov.get("htf_1h_trend_gate_enabled")),
        ribbon_min_pts=float(ov.get("min_ribbon_sep_pts") or 4.0),
    )