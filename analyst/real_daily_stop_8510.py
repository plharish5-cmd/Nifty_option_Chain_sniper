"""Independent daily real-money profit/loss circuit breakers per strategy bucket (paper unaffected)."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

PTS_CHOICES = (40, 50, 60, 70, 80, 100)

BUCKET_CFG_KEY = {
    "ema8_prototype": "ema8_prototype",
    "ema8_prototype_1hr": "ema8_prototype_1hr",
    "flagship": "flagship_1h_pa",
    "reversal": "reversal",
}

SCANNER_ROW_KEY = {
    "ema8_prototype": "ema8_prototype",
    "ema8_prototype_1hr": "ema8_prototype_1hr",
    "flagship": "flagship_1h",
    "reversal": "crossover_reversal",
}

REAL_STOP_KEYS = (
    "real_profit_stop_enabled",
    "real_profit_stop_pts",
    "real_loss_stop_enabled",
    "real_loss_stop_pts",
    "real_stop_reset_ts",
)


def normalize_pts(val: Any) -> int:
    try:
        p = int(val)
    except (TypeError, ValueError):
        p = 40
    return p if p in PTS_CHOICES else 40


def real_stop_defaults() -> Dict[str, Any]:
    return {
        "real_profit_stop_enabled": False,
        "real_profit_stop_pts": 40,
        "real_loss_stop_enabled": False,
        "real_loss_stop_pts": 40,
        "real_stop_reset_ts": "",
    }


def merge_real_stop_cfg(block: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = real_stop_defaults()
    if isinstance(block, dict):
        for k in REAL_STOP_KEYS:
            if k in block:
                out[k] = block[k]
    out["real_profit_stop_enabled"] = bool(out.get("real_profit_stop_enabled"))
    out["real_loss_stop_enabled"] = bool(out.get("real_loss_stop_enabled"))
    out["real_profit_stop_pts"] = normalize_pts(out.get("real_profit_stop_pts"))
    out["real_loss_stop_pts"] = normalize_pts(out.get("real_loss_stop_pts"))
    out["real_stop_reset_ts"] = str(out.get("real_stop_reset_ts") or "")
    return out


def cfg_block(scanner_cfg: Dict[str, Any], bucket: str) -> Dict[str, Any]:
    key = BUCKET_CFG_KEY.get(bucket, bucket)
    raw = (scanner_cfg or {}).get(key)
    return raw if isinstance(raw, dict) else {}


def load_real_stop_cfg(scanner_cfg: Dict[str, Any], bucket: str) -> Dict[str, Any]:
    return merge_real_stop_cfg(cfg_block(scanner_cfg, bucket))


def strategy_id_to_bucket(strategy_id: str) -> Optional[str]:
    sid = str(strategy_id or "").upper()
    if sid.startswith("EMA8_PROTOTYPE_1HR"):
        return "ema8_prototype_1hr"
    if sid.startswith("EMA8_PROTOTYPE"):
        return "ema8_prototype"
    if sid.startswith("CROSSOVER"):
        return "reversal"
    if "FLAGSHIP" in sid or sid.startswith("PA_SR") or sid.startswith("H1_"):
        return "flagship"
    return None


def _position_matches_bucket(strategy_id: str, bucket: str) -> bool:
    b = strategy_id_to_bucket(strategy_id)
    return b == bucket if b else False


def _ist_session_day(now: Optional[datetime] = None) -> str:
    dt = now or datetime.now(IST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    return dt.strftime("%Y-%m-%d")


def _session_floor_iso(session_day: str) -> str:
    return f"{session_day} 00:00:00"


def _effective_reset_ts(cfg: Dict[str, Any], session_day: str) -> str:
    raw = str(cfg.get("real_stop_reset_ts") or "").strip()
    if raw and session_day in raw:
        return raw
    return f"{session_day} 00:00:00"


def _spot_pts(row: Dict[str, Any]) -> float:
    try:
        ent = float(row.get("spot_entry") or 0.0)
        ex = float(row.get("spot_exit") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if ent <= 0 or ex <= 0:
        return 0.0
    sid = str(row.get("strategy_id") or "").upper()
    sym = str(row.get("symbol") or "").upper()
    is_long = "LONG" in sid or sid.endswith("_LONG") or " CE" in sym or sym.endswith("CE")
    return float(ex - ent) if is_long else float(ent - ex)


def _opt_pts(row: Dict[str, Any]) -> float:
    try:
        ent = float(row.get("entry_price") or 0.0)
        ex = float(row.get("exit_price") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if ent <= 0 or ex <= 0:
        return 0.0
    return float(ex - ent)


def _exit_after_reset(row: Dict[str, Any], reset_ts: str) -> bool:
    et = str(row.get("exit_time") or "")
    if not et:
        return False
    reset_cmp = reset_ts.replace(" IST", "").strip()
    exit_cmp = et.replace(" IST", "").strip()
    return exit_cmp >= reset_cmp


def sum_today_real_pts(
    ledger_db: str,
    bucket: str,
    reset_ts: str,
    session_day: str,
) -> Dict[str, float]:
    net_opt = 0.0
    net_spot = 0.0
    try:
        with sqlite3.connect(ledger_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT strategy_id, symbol, entry_price, exit_price, spot_entry, spot_exit,
                       exit_time, live_filled
                FROM positions
                WHERE status='CLOSED' AND COALESCE(live_filled, 0)=1
                """
            ).fetchall()
        for r in rows:
            row = dict(r)
            if not _position_matches_bucket(str(row.get("strategy_id") or ""), bucket):
                continue
            if session_day not in str(row.get("exit_time") or ""):
                continue
            if not _exit_after_reset(row, reset_ts):
                continue
            net_opt += _opt_pts(row)
            net_spot += _spot_pts(row)
    except Exception:
        pass
    return {
        "real_today_opt_pts": round(net_opt, 2),
        "real_today_spot_pts": round(net_spot, 2),
    }


def evaluate_real_daily_halt(cfg: Dict[str, Any], net_opt: float, net_spot: float) -> Tuple[bool, str]:
    profit_on = bool(cfg.get("real_profit_stop_enabled"))
    loss_on = bool(cfg.get("real_loss_stop_enabled"))
    profit_pts = normalize_pts(cfg.get("real_profit_stop_pts"))
    loss_pts = normalize_pts(cfg.get("real_loss_stop_pts"))
    if profit_on and (net_opt >= profit_pts or net_spot >= profit_pts):
        return True, f"REAL STOPPED TODAY: +{profit_pts}pt Profit Cap"
    if loss_on and (net_opt <= -loss_pts or net_spot <= -loss_pts):
        return True, f"REAL STOPPED TODAY: -{loss_pts}pt SL Cap"
    return False, ""


def real_stop_telemetry(backend: Any, bucket: str) -> Dict[str, Any]:
    cfg = load_real_stop_cfg(getattr(backend, "scanner_cfg", {}) or {}, bucket)
    session_day = _ist_session_day()
    reset_ts = _effective_reset_ts(cfg, session_day)
    pts = sum_today_real_pts(str(getattr(backend, "ledger_db", "") or ""), bucket, reset_ts, session_day)
    halted, reason = evaluate_real_daily_halt(cfg, pts["real_today_opt_pts"], pts["real_today_spot_pts"])
    return {
        **{k: cfg[k] for k in REAL_STOP_KEYS if k != "real_stop_reset_ts"},
        "real_stop_reset_ts": cfg.get("real_stop_reset_ts") or "",
        **pts,
        "real_daily_halted": halted,
        "real_daily_halt_reason": reason if halted else "",
    }


def apply_real_stop_updates(block: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    merged = merge_real_stop_cfg(block)
    u = updates or {}
    for k in ("real_profit_stop_enabled", "real_loss_stop_enabled"):
        if k in u:
            merged[k] = u[k] is True or str(u[k]).lower() in ("true", "1", "on", "yes")
    for k in ("real_profit_stop_pts", "real_loss_stop_pts"):
        if k in u:
            merged[k] = normalize_pts(u[k])
    if u.get("reset_real_daily_stop") is True or str(u.get("reset_real_daily_stop", "")).lower() in (
        "true",
        "1",
        "yes",
    ):
        merged["real_stop_reset_ts"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    for k, v in merged.items():
        block[k] = v
    return merged


def real_money_is_halted(backend: Any, strategy_id: str) -> Tuple[bool, str, Optional[str]]:
    bucket = strategy_id_to_bucket(strategy_id)
    if not bucket:
        return False, "", None
    telem = real_stop_telemetry(backend, bucket)
    if telem.get("real_daily_halted"):
        label = {
            "ema8_prototype": "8 EMA Prototype",
            "ema8_prototype_1hr": "1HR 8 EMA Prototype",
            "flagship": "1HR Flagship",
            "reversal": "8 EMA Reversal",
        }.get(bucket, bucket)
        reason = (
            f"REAL HALTED TODAY — {label} Daily Real Profit/SL Cap Reached; Paper unaffected — "
            + str(telem.get("real_daily_halt_reason") or "")
        )
        return True, reason, bucket
    return False, "", bucket


def attach_real_stop_to_row(backend: Any, row: Dict[str, Any], bucket: str) -> None:
    try:
        row.update(real_stop_telemetry(backend, bucket))
    except Exception:
        pass