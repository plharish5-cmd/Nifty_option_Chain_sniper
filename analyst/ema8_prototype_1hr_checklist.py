"""12-point institutional trend identifier for 1HR 8 EMA Prototype (closed 1H bars t-1, t-2 only)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")

DEFAULT_CHECKLIST_CFG = {
    "checklist_enabled": True,
    "tier2_min_pass": 4,
    "target_mode": "40",
    "profit_lock_pts": 40.0,
    "wick_clearance_pts": 40.0,
    "max_entries_per_trend_leg": 1,
    "last_entry_hhmm": "14:30",
    "live_trade_enabled": True,
    "sl_pts": 100.0,
    "target_pts": 40.0,
}


def merge_checklist_cfg(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = dict(DEFAULT_CHECKLIST_CFG)
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if k in out or k.startswith("checklist") or k in (
                "tier2_min_pass",
                "target_mode",
                "profit_lock_pts",
                "last_entry_hhmm",
                "live_trade_enabled",
                "sl_pts",
                "target_pts",
                "real_profit_stop_enabled",
                "real_profit_stop_pts",
                "real_loss_stop_enabled",
                "real_loss_stop_pts",
            ):
                out[k] = v
    return out


def _hhmm_ge(now_hm: str, cutoff: str) -> bool:
    return str(now_hm or "00:00")[:5] >= str(cutoff or "14:30")[:5]


def _atr14(h: pd.Series, l: pd.Series, c: pd.Series, period: int = 14) -> pd.Series:
    prev = c.shift(1)
    tr = pd.concat([(h - l).abs(), (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def _adx14(h: pd.Series, l: pd.Series, c: pd.Series, period: int = 14) -> Tuple[float, float, float]:
    if len(c) < period + 3:
        return 0.0, 0.0, 0.0
    up = h.diff()
    dn = -l.diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    atr = _atr14(h, l, c, period)
    plus_di = 100 * pd.Series(plus_dm, index=c.index).ewm(alpha=1 / period, adjust=False).mean() / atr
    minus_di = 100 * pd.Series(minus_dm, index=c.index).ewm(alpha=1 / period, adjust=False).mean() / atr
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0)
    adx = dx.ewm(alpha=1 / period, adjust=False).mean()
    i1, i2 = -2, -3
    return float(adx.iloc[i1]), float(plus_di.iloc[i1]), float(minus_di.iloc[i1])


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _wick_levels(b1h: pd.DataFrame, lookback: int = 12) -> Tuple[float, float]:
    """Nearest resistance (upper wick ceiling) and support (lower wick floor) on closed 1H bars."""
    if b1h is None or len(b1h) < 3:
        return 0.0, 0.0
    sub = b1h.iloc[-(lookback + 2) : -1].copy()
    if sub.empty:
        return 0.0, 0.0
    res_levels: List[float] = []
    sup_levels: List[float] = []
    for _, row in sub.iterrows():
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        rng = max(h - l, 1e-6)
        upper_w = h - max(o, c)
        lower_w = min(o, c) - l
        if upper_w / rng >= 0.5:
            res_levels.append(h)
        if lower_w / rng >= 0.5:
            sup_levels.append(l)
    nr = max(res_levels) if res_levels else float(sub["high"].max())
    ns = min(sup_levels) if sup_levels else float(sub["low"].min())
    return nr, ns


def compute_leg_id(proto_state: Dict[str, Any], session_day: str, side: str) -> str:
    arm = proto_state.get("arm") or {}
    cross_ts = int(arm.get("cross_bar_open_ts") or 0)
    direction = str(arm.get("direction") or side or "").upper()
    trend = "BULL" if direction in ("LONG", "CE", "BULL") else "BEAR"
    if cross_ts <= 0:
        cross_ts = int(datetime.now(IST).timestamp())
    return f"{session_day}:{trend}:{cross_ts}"


@dataclass
class GateResult:
    ok: bool
    reason: str = ""


def evaluate_1hr_8ema_checklist(
    *,
    b1h: pd.DataFrame,
    b15: Optional[pd.DataFrame],
    spot: float,
    side: str,
    cfg: Optional[Dict[str, Any]] = None,
    proto_state: Optional[Dict[str, Any]] = None,
    session_day: str = "",
    now_hm: str = "",
    board_reads: Optional[Dict[str, Any]] = None,
    htf_close: Optional[float] = None,
    htf_ema8: Optional[float] = None,
    prior_day_mid: Optional[float] = None,
    vwap: Optional[float] = None,
    cpr_top: Optional[float] = None,
    cpr_bottom: Optional[float] = None,
    pcr: Optional[float] = None,
    pe_doi: Optional[float] = None,
    ce_doi: Optional[float] = None,
    bridge_opposing: bool = False,
) -> Dict[str, Any]:
    """Evaluate Tier 1 (all 6) + Tier 2 (min N of 6). Uses closed 1H bars at iloc[-2] and iloc[-3]."""
    merged = merge_checklist_cfg(cfg)
    if not bool(merged.get("checklist_enabled", True)):
        return {
            "ok": True,
            "allowed": True,
            "checklist_disabled": True,
            "sl_pts": float(merged.get("sl_pts", 100)),
            "target_pts": _resolve_target_pts(merged),
            "profit_lock_pts": float(merged.get("profit_lock_pts", 40)),
            "live_enabled": bool(merged.get("live_trade_enabled", False)),
        }

    proto_state = proto_state if isinstance(proto_state, dict) else {}
    bull = str(side).upper() in ("LONG", "CE", "BULL")
    want = "CE" if bull else "PE"
    tier1: Dict[str, Dict[str, Any]] = {}
    tier2: Dict[str, Dict[str, Any]] = {}
    block_reasons: List[str] = []

    if b1h is None or len(b1h) < 12:
        return _blocked("1H history insufficient", merged, tier1, tier2)

    c = b1h["close"]
    h = b1h["high"]
    l = b1h["low"]
    o = b1h["open"]
    e4 = _ema(c, 4)
    e8 = _ema(c, 8)
    e4_1, e8_1 = float(e4.iloc[-2]), float(e8.iloc[-2])
    e4_2, e8_2 = float(e4.iloc[-3]), float(e8.iloc[-3])
    entry_ema8_level = round(e8_1, 2)

    # 1 — direction lock
    if want == "CE":
        g1 = e4_1 > e8_1
        tier1["1_ema_direction"] = {"ok": g1, "reason": "" if g1 else "1H 4 EMA not above 8 EMA (CE blocked)"}
    else:
        g1 = e4_1 < e8_1
        tier1["1_ema_direction"] = {"ok": g1, "reason": "" if g1 else "1H 4 EMA not below 8 EMA (PE blocked)"}

    # 2 — 45° slope + ribbon
    atr_s = _atr14(h, l, c, 14)
    atr1 = float(atr_s.iloc[-2]) if len(atr_s) >= 2 else 0.0
    slope = abs(e8_1 - e8_2) / atr1 if atr1 > 0 else 0.0
    ribbon1 = abs(e4_1 - e8_1)
    ribbon2 = abs(e4_2 - e8_2)
    slope_ok = 0.12 <= slope <= 0.55 if atr1 > 0 else False
    trending_up = e8_1 > e8_2
    trending_dn = e8_1 < e8_2
    dir_ok = (bull and trending_up) or ((not bull) and trending_dn)
    ribbon_ok = ribbon1 >= 0.50 * ribbon2 if ribbon2 > 0 else ribbon1 > 0
    g2 = slope_ok and dir_ok and ribbon_ok
    tier1["2_closed_45deg_slope"] = {
        "ok": g2,
        "reason": "" if g2 else f"slope/ribbon fail (slope={slope:.3f}, ribbon {ribbon1:.2f}/{ribbon2:.2f})",
    }

    # 3 — swing structure (simplified HH/HL or LH/LL on last 3 closed lows/highs)
    lows = [float(l.iloc[i]) for i in (-2, -3, -4)]
    highs = [float(h.iloc[i]) for i in (-2, -3, -4)]
    if bull:
        g3 = lows[-1] >= lows[-2] >= lows[-3] or highs[-1] >= highs[-2]
        msg = "" if g3 else "1H swing structure not HH/HL for CE"
    else:
        g3 = highs[-1] <= highs[-2] <= highs[-3] or lows[-1] <= lows[-2]
        msg = "" if g3 else "1H swing structure not LH/LL for PE"
    tier1["3_swing_structure"] = {"ok": g3, "reason": msg}

    # 4 — wick S/R clearance
    nr, ns = _wick_levels(b1h)
    clearance = float(merged.get("wick_clearance_pts", 40.0))
    if bull:
        dist = nr - entry_ema8_level if nr > 0 else 999.0
        g4 = dist >= clearance
        tier1["4_wick_sr_clearance"] = {
            "ok": g4,
            "reason": "" if g4 else f"1H wick resistance {nr:.1f} only {dist:.1f} pts above 8 EMA (need {clearance})",
        }
    else:
        dist = entry_ema8_level - ns if ns > 0 else 999.0
        g4 = dist >= clearance
        tier1["4_wick_sr_clearance"] = {
            "ok": g4,
            "reason": "" if g4 else f"1H wick support {ns:.1f} only {dist:.1f} pts below 8 EMA (need {clearance})",
        }

    # 5 — first touch leg lock
    leg_id = compute_leg_id(proto_state, session_day or datetime.now(IST).strftime("%Y-%m-%d"), side)
    leg_counts = proto_state.setdefault("leg_entry_counts", {})
    used = int(leg_counts.get(leg_id, 0))
    max_leg = int(merged.get("max_entries_per_trend_leg", 1))
    g5 = used < max_leg
    tier1["5_first_touch_leg_lock"] = {
        "ok": g5,
        "reason": "" if g5 else f"leg {leg_id} already used ({used}/{max_leg})",
    }

    # 6 — session cutoff
    cutoff = str(merged.get("last_entry_hhmm", "14:30"))
    g6 = not _hhmm_ge(now_hm, cutoff)
    tier1["6_session_cutoff"] = {
        "ok": g6,
        "reason": "" if g6 else f"Past {cutoff} IST late-entry cutoff",
    }

    tier1_ok = all(v.get("ok") for v in tier1.values())

    # Tier 2
    adx1, pdi, mdi = _adx14(h, l, c, 14)
    adx2, _, _ = _adx14(h.iloc[:-1], l.iloc[:-1], c.iloc[:-1], 14)
    if want == "CE":
        adx_ok = adx1 >= 22.0 and adx1 >= adx2 and pdi > mdi
    else:
        adx_ok = adx1 >= 22.0 and adx1 >= adx2 and mdi > pdi
    tier2["7_adx_strength"] = {"ok": adx_ok, "reason": "" if adx_ok else f"ADX/DI fail (ADX={adx1:.1f})"}

    vw = float(vwap) if vwap else spot
    ctop = float(cpr_top) if cpr_top else spot + 1
    cbot = float(cpr_bottom) if cpr_bottom else spot - 1
    if want == "CE":
        vwap_ok = spot >= vw and spot >= ctop
    else:
        vwap_ok = spot <= vw and spot <= cbot
    if vwap is None and cpr_top is None:
        vwap_ok = True
        vwap_reason = "VWAP/CPR not wired — pass"
    else:
        vwap_reason = "" if vwap_ok else "VWAP/CPR anchor mismatch"
    tier2["8_vwap_cpr_anchors"] = {"ok": vwap_ok, "reason": vwap_reason}

    hdc = float(htf_close) if htf_close else spot
    he8 = float(htf_ema8) if htf_ema8 else spot
    pmid = float(prior_day_mid) if prior_day_mid else spot
    if want == "CE":
        htf_ok = hdc >= he8 and hdc >= pmid
    else:
        htf_ok = hdc <= he8 and hdc <= pmid
    if htf_close is None:
        htf_ok = True
        htf_reason = "HTF not wired — pass"
    else:
        htf_reason = "" if htf_ok else "HTF regime not aligned"
    tier2["9_htf_regime_bias"] = {"ok": htf_ok, "reason": htf_reason}

    body = abs(float(c.iloc[-2]) - float(o.iloc[-2]))
    rng = max(float(h.iloc[-2]) - float(l.iloc[-2]), 1e-6)
    close_pos = (float(c.iloc[-2]) - float(l.iloc[-2])) / rng
    body_ok = body / rng >= 0.60
    if want == "CE":
        imp_ok = body_ok and close_pos >= 0.75
    else:
        imp_ok = body_ok and close_pos <= 0.25
    tier2["10_impulse_candle_quality"] = {
        "ok": imp_ok,
        "reason": "" if imp_ok else "Prior 1H impulse bar quality weak",
    }

    bb_ok = True
    bb_reason = ""
    if b15 is not None and len(b15) >= 22:
        sma = b15["close"].rolling(20, min_periods=5).mean()
        std = b15["close"].rolling(20, min_periods=5).std().fillna(15.0)
        ubb = sma + 2 * std
        bb_ok = float(ubb.iloc[-2]) >= float(ubb.iloc[-3])
        bb_reason = "" if bb_ok else "15m upper BB declining"
    tier2["11_15m_upper_bb_guard"] = {"ok": bb_ok, "reason": bb_reason or ("15m missing — pass" if b15 is None else "")}

    pcr_v = float(pcr) if pcr is not None else None
    pe_v = float(pe_doi) if pe_doi is not None else 0.0
    ce_v = float(ce_doi) if ce_doi is not None else 0.0
    if pcr_v is None and board_reads:
        pcr_v = float(board_reads.get("pcr") or 0) or None
    if want == "CE":
        oi_ok = (pe_v > ce_v and (pcr_v is None or pcr_v >= 1.0)) and not bridge_opposing
    else:
        oi_ok = (ce_v > pe_v and (pcr_v is None or pcr_v <= 0.80)) and not bridge_opposing
    if pcr_v is None and pe_doi is None:
        oi_ok = not bridge_opposing
        oi_reason = "OI detail missing — bridge-only check"
    else:
        oi_reason = "" if oi_ok else "OI/PCR/8600 bridge opposing"
    tier2["12_oi_pcr_8600_bridge"] = {"ok": oi_ok, "reason": oi_reason}

    tier2_score = sum(1 for v in tier2.values() if v.get("ok"))
    tier2_min = int(merged.get("tier2_min_pass", 4))
    tier2_ok = tier2_score >= tier2_min

    for d in (tier1, tier2):
        for v in d.values():
            if not v.get("ok") and v.get("reason"):
                block_reasons.append(str(v["reason"]))

    allowed = tier1_ok and tier2_ok
    sl_pts = float(merged.get("sl_pts", 100))
    target_pts = _resolve_target_pts(merged)
    profit_lock = float(merged.get("profit_lock_pts", 40))

    return {
        "ok": True,
        "allowed": allowed,
        "want_side": want,
        "tier1_gates": tier1,
        "tier2_filters": tier2,
        "tier1_pass": sum(1 for v in tier1.values() if v.get("ok")),
        "tier1_total": len(tier1),
        "tier2_score": tier2_score,
        "tier2_min_pass": tier2_min,
        "tier2_total": len(tier2),
        "block_reasons": block_reasons,
        "leg_id": leg_id,
        "entry_ema8_level": entry_ema8_level,
        "nearest_resistance": round(nr, 2),
        "nearest_support": round(ns, 2),
        "sl_pts": sl_pts,
        "target_pts": target_pts,
        "profit_lock_pts": profit_lock,
        "live_enabled": bool(merged.get("live_trade_enabled", False)),
        "target_mode": str(merged.get("target_mode", "40")),
    }


def _resolve_target_pts(merged: Dict[str, Any]) -> float:
    mode = str(merged.get("target_mode", "40")).upper()
    if mode == "30":
        return 30.0
    if mode in ("40", ""):
        return float(merged.get("target_pts", 40.0))
    if mode == "WICK_SR_TRAIL":
        return float(merged.get("target_pts", 40.0))
    try:
        return float(mode)
    except (TypeError, ValueError):
        return 40.0


def _blocked(reason: str, merged: Dict[str, Any], t1: Dict, t2: Dict) -> Dict[str, Any]:
    return {
        "ok": True,
        "allowed": False,
        "tier1_gates": t1,
        "tier2_filters": t2,
        "tier1_pass": 0,
        "tier1_total": 6,
        "tier2_score": 0,
        "tier2_min_pass": int(merged.get("tier2_min_pass", 4)),
        "tier2_total": 6,
        "block_reasons": [reason],
        "sl_pts": float(merged.get("sl_pts", 100)),
        "target_pts": _resolve_target_pts(merged),
        "profit_lock_pts": float(merged.get("profit_lock_pts", 40)),
        "live_enabled": bool(merged.get("live_trade_enabled", False)),
    }


def build_context_from_engine(
    engine: Any,
    b1h: pd.DataFrame,
    spot: float,
    cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    *,
    board_reads: Optional[Dict[str, Any]] = None,
    b15: Optional[pd.DataFrame] = None,
) -> Dict[str, Any]:
    """Collect optional HTF/VWAP/CPR hints from engine telemetry when present."""
    telem = getattr(engine, "cached_telemetry", {}) or {}
    ind = telem.get("indicators") if isinstance(telem.get("indicators"), dict) else {}
    arm = proto_state.get("arm") or {}
    side = "CE" if str(arm.get("direction")).upper() == "LONG" else "PE"
    bridge = board_reads or {}
    opposing = str(bridge.get("verdict") or "").upper() in ("OPPOSE", "BLOCK", "NO_TRADE")
    return dict(
        b1h=b1h,
        b15=b15,
        spot=float(spot),
        side=side,
        cfg=cfg,
        proto_state=proto_state,
        session_day=datetime.now(IST).strftime("%Y-%m-%d"),
        now_hm=datetime.now(IST).strftime("%H:%M"),
        board_reads=bridge,
        vwap=ind.get("vwap") or telem.get("vwap"),
        cpr_top=ind.get("cpr_top"),
        cpr_bottom=ind.get("cpr_bottom"),
        pcr=bridge.get("pcr") or ind.get("pcr"),
        pe_doi=bridge.get("pe_doi_delta"),
        ce_doi=bridge.get("ce_doi_delta"),
        bridge_opposing=opposing,
        htf_close=ind.get("daily_close"),
        htf_ema8=ind.get("daily_ema8"),
        prior_day_mid=ind.get("prior_day_mid"),
    )


def gate_signals_before_entry(
    engine: Any,
    sigs: List[Dict[str, Any]],
    b1h: pd.DataFrame,
    spot: float,
    cfg: Dict[str, Any],
    proto_state: Dict[str, Any],
    *,
    board_reads: Optional[Dict[str, Any]] = None,
    b15: Optional[pd.DataFrame] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Run checklist; block signals when not allowed (exits unaffected — no BUY signals)."""
    if not sigs:
        arm = proto_state.get("arm") or {}
        side = "CE" if str(arm.get("direction")).upper() == "LONG" else "PE"
        ctx = build_context_from_engine(
            engine, b1h, spot, cfg, proto_state, board_reads=board_reads, b15=b15
        )
        ctx["side"] = side
        telem = evaluate_1hr_8ema_checklist(**ctx)
        engine.__dict__["_proto1hr_checklist"] = telem
        return [], telem
    ctx = build_context_from_engine(
        engine, b1h, spot, cfg, proto_state, board_reads=board_reads, b15=b15
    )
    sid = str(sigs[0].get("strategy_id") or "")
    ctx["side"] = "CE" if "LONG" in sid.upper() else "PE"
    telem = evaluate_1hr_8ema_checklist(**ctx)
    engine.__dict__["_proto1hr_checklist"] = telem
    if not telem.get("allowed"):
        return [], telem
    leg_id = telem.get("leg_id")
    if leg_id:
        leg_counts = proto_state.setdefault("leg_entry_counts", {})
        leg_counts[str(leg_id)] = int(leg_counts.get(str(leg_id), 0)) + len(sigs)
    for s in sigs:
        s["sl_pts"] = float(telem.get("sl_pts", cfg.get("sl_pts", 100)))
        s["target_pts"] = float(telem.get("target_pts", cfg.get("target_pts", 40)))
        s["checklist"] = telem
    return sigs, telem


def checklist_summary_for_ui(telem: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(telem, dict):
        return {}
    return {
        "tier1_line": f"Tier 1: {telem.get('tier1_pass', 0)}/{telem.get('tier1_total', 6)}",
        "tier2_line": f"Tier 2: {telem.get('tier2_score', 0)}/{telem.get('tier2_total', 6)} (need {telem.get('tier2_min_pass', 4)})",
        "entry_ema8_level": telem.get("entry_ema8_level"),
        "nearest_resistance": telem.get("nearest_resistance"),
        "nearest_support": telem.get("nearest_support"),
        "block_reasons": telem.get("block_reasons") or [],
        "allowed": telem.get("allowed"),
        "sl_pts": telem.get("sl_pts"),
        "target_pts": telem.get("target_pts"),
        "profit_lock_pts": telem.get("profit_lock_pts"),
        "live_enabled": telem.get("live_enabled"),
    }