"""Causal PE-CE regime labels, CUSUM, futures quadrant (StockMojo-style heuristics)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple


def fut_quadrant(fut_price_chg_5m: float, fut_oi_chg_5m: float) -> str:
    if abs(fut_price_chg_5m) < 1e-9 and abs(fut_oi_chg_5m) < 1e-9:
        return "NEUTRAL"
    up = fut_price_chg_5m > 0
    oi_up = fut_oi_chg_5m > 0
    if up and oi_up:
        return "LONG_BUILDUP"
    if up and not oi_up:
        return "SHORT_COVERING"
    if not up and oi_up:
        return "SHORT_BUILDUP"
    return "LONG_UNWINDING"


def ols_slope(xs: List[float], ys: List[float]) -> Optional[float]:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 1e-12:
        return None
    return num / den


def ema5(values: List[float]) -> Optional[float]:
    if not values:
        return None
    k = 2.0 / (5.0 + 1.0)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1.0 - k)
    return e


def update_cusum(
    cusum_dn: float,
    cusum_up: float,
    net_5m: float,
    *,
    net_bar: float = 0.0,
    cap: float = 12.0,
    decay: float = 0.35,
) -> Tuple[float, float]:
    """Bidirectional zero-ref CUSUM with clamp and decay on sustained opposite flow."""
    step = net_bar if abs(net_bar) >= 0.2 else (net_5m / 8.0 if abs(net_5m) > 1e-9 else 0.0)
    if step < 0:
        cusum_dn = max(-cap, min(0.0, cusum_dn + step))
        cusum_up = max(0.0, cusum_up * (1.0 - decay))
    elif step > 0:
        cusum_up = min(cap, max(0.0, cusum_up + step))
        relief = step * 1.5 + max(0.0, net_5m) / 6.0
        if cusum_dn <= -cap + 0.5:
            relief += max(0.0, net_5m) * 0.35
        cusum_dn = min(0.0, cusum_dn + relief)
    else:
        cusum_dn = min(0.0, cusum_dn * (1.0 - decay * 0.5))
        cusum_up = max(0.0, cusum_up * (1.0 - decay * 0.5))
    return round(cusum_dn, 4), round(cusum_up, 4)


def classify_opt_state(m: Dict[str, Any]) -> Tuple[str, str, str, str]:
    """Return opt_state, buy_gate, sell_gate, reason (gates: ALLOW/CAUTION/BLOCK)."""
    net5 = float(m.get("net_5m") or 0.0)
    net1 = float(m.get("pe_ce_delta_last") or 0.0)
    pe5 = float(m.get("pe_5m") or 0.0)
    ce5 = float(m.get("ce_5m") or 0.0)
    cdn = float(m.get("cusum_dn") or 0.0)
    cup = float(m.get("cusum_up") or 0.0)
    neg_s = int(m.get("neg_streak_polls") or 0)
    open_pace = float(m.get("open_pe_pace") or 0.0)
    quad = str(m.get("fut_quadrant") or "")

    if net5 <= -10.0 or (neg_s >= 5 and net5 <= -5.0):
        return "BEARISH_ROLLOVER", "BLOCK", "ALLOW", f"5m PE−CE {net5:.1f}L / {neg_s} neg polls"
    if pe5 >= 8.0 and net5 >= 6.0 and net1 >= 0:
        return "PUT_EXHAUSTION_TOP_WARN", "CAUTION", "ALLOW", "Put 5m heavy; latest bar add fading (top risk)"
    if net1 < 0 and (neg_s >= 2 or (neg_s >= 1 and net5 >= 8.0)):
        if net5 > 0 or (net5 > -6.0 and ce5 >= pe5):
            return "CALL_COVER_MASK_FAKE_BULL", "CAUTION", "ALLOW", "Call cover masks weak net PE−CE bar"
    if ce5 > 8.0 and net5 < -3.0:
        return "CALL_BUILDUP_BEAR", "BLOCK", "ALLOW", "Call buildup with negative 5m PE−CE"
    if ce5 < -5.0 and net5 > 3.0:
        return "CALL_UNWIND_BOUNCE", "ALLOW", "CAUTION", "Call unwind supports bounce"
    if cdn <= -8.0 and net5 > 4.0 and net1 > 0:
        return "BOTTOM_REVERSAL_WARN", "ALLOW", "CAUTION", f"CUSUM dn {cdn:.1f} recovering (5m +{net5:.1f}L)"
    if net5 > 8.0 and open_pace > 0 and net1 >= 0:
        return "BULL_CONFIRMED", "ALLOW", "CAUTION", f"5m PE−CE +{net5:.1f}L vs open pace"
    if abs(net5) < 2.0 and abs(net1) < 0.5:
        return "NEUTRAL_OR_FADING", "ALLOW", "ALLOW", "Flow faded / neutral"
    if net5 < 0:
        return "BEARISH_ROLLOVER", "CAUTION", "ALLOW", f"Mild bear flow 5m {net5:.1f}L"
    return "NEUTRAL_OR_FADING", "ALLOW", "ALLOW", quad or "Mixed flow"