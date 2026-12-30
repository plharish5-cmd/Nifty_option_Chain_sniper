"""8510 native PE-CE flow / slope / streak tracker from DhanOIEngine snapshots only.

No extra HTTP — ingests parsed option-chain OI already fetched by analyst.dhan_oi_engine.
Default mode log_only: observational, never blocks orders.
"""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_PATH = ROOT / "data" / "terminal8510" / "pece_momentum_state.json"

LAKHS = 100_000.0
DEFAULT_CFG: Dict[str, Any] = {
    "mode": "log_only",
    "max_samples": 480,
    "bearish_5m_lakhs": -10.0,
    "bullish_5m_lakhs": 10.0,
    "streak_polls": 5,
    "persist": True,
}


def _to_lakhs(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v / LAKHS


@dataclass
class PeCePoll:
    ts: float
    put_oi_chg_day: float
    call_oi_chg_day: float
    pe_ce_day: float
    pcr_total: Optional[float]
    fut_oi_chg_day: Optional[float]
    pe_ce_delta_last: float = 0.0
    put_delta_last: float = 0.0
    call_delta_last: float = 0.0


def _session_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).date().isoformat()


def _state_label(
    pe_ce_5m_sum: float,
    neg_streak: int,
    pos_streak: int,
    *,
    bear_5m: float,
    bull_5m: float,
    streak_n: int,
) -> str:
    if pe_ce_5m_sum < bear_5m or neg_streak >= streak_n:
        return "BEARISH_ROLLOVER"
    if pe_ce_5m_sum < 0:
        return "CAUTION_BEAR"
    if pe_ce_5m_sum > bull_5m or pos_streak >= streak_n:
        return "BULLISH_FLOW"
    if pe_ce_5m_sum > 0:
        return "CAUTION_BULL"
    return "NEUTRAL"


class PeCeMomentumTracker:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None, state_path: Optional[Path] = None):
        merged = {**DEFAULT_CFG, **(cfg or {})}
        self.mode = str(merged.get("mode") or "log_only").lower()
        self.max_samples = int(merged.get("max_samples") or 480)
        self.bearish_5m_lakhs = float(merged.get("bearish_5m_lakhs", -10.0))
        self.bullish_5m_lakhs = float(merged.get("bullish_5m_lakhs", 10.0))
        self.streak_polls = int(merged.get("streak_polls") or 5)
        self.persist = bool(merged.get("persist", True))
        self._path = Path(state_path or DEFAULT_STATE_PATH)
        self._session_day: Optional[str] = None
        self._samples: Deque[PeCePoll] = deque(maxlen=self.max_samples)
        self._last_ts: Optional[float] = None
        self._load_state()

    def _load_state(self) -> None:
        if not self.persist or not self._path.is_file():
            return
        try:
            doc = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        day = str(doc.get("session_day") or "")
        if day != datetime.now(IST).date().isoformat():
            return
        self._session_day = day
        for row in doc.get("samples") or []:
            if not isinstance(row, dict):
                continue
            try:
                self._samples.append(
                    PeCePoll(
                        ts=float(row["ts"]),
                        put_oi_chg_day=float(row["put_oi_chg_day"]),
                        call_oi_chg_day=float(row["call_oi_chg_day"]),
                        pe_ce_day=float(row["pe_ce_day"]),
                        pcr_total=row.get("pcr_total"),
                        fut_oi_chg_day=row.get("fut_oi_chg_day"),
                        pe_ce_delta_last=float(row.get("pe_ce_delta_last") or 0),
                        put_delta_last=float(row.get("put_delta_last") or 0),
                        call_delta_last=float(row.get("call_delta_last") or 0),
                    )
                )
            except (TypeError, ValueError, KeyError):
                continue
        if self._samples:
            self._last_ts = self._samples[-1].ts

    def _save_state(self) -> None:
        if not self.persist or not self._session_day:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "session_day": self._session_day,
            "samples": [
                {
                    "ts": s.ts,
                    "put_oi_chg_day": s.put_oi_chg_day,
                    "call_oi_chg_day": s.call_oi_chg_day,
                    "pe_ce_day": s.pe_ce_day,
                    "pcr_total": s.pcr_total,
                    "fut_oi_chg_day": s.fut_oi_chg_day,
                    "pe_ce_delta_last": s.pe_ce_delta_last,
                    "put_delta_last": s.put_delta_last,
                    "call_delta_last": s.call_delta_last,
                }
                for s in self._samples
            ],
        }
        try:
            fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), prefix="pece_momentum_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, allow_nan=False)
            os.replace(tmp, self._path)
        except Exception as exc:
            log.debug("pece_momentum state save skipped: %s", exc)

    def _reset_session_if_needed(self, ts: float) -> None:
        day = _session_day(ts)
        if self._session_day != day:
            self._samples.clear()
            self._last_ts = None
            self._session_day = day

    def ingest_snapshot(
        self,
        snapshot: Dict[str, Any],
        *,
        fut_oi_chg_day: Optional[float] = None,
    ) -> bool:
        """Append one Dhan OI OK snapshot; return False if deduped or invalid."""
        if not isinstance(snapshot, dict) or str(snapshot.get("status") or "") != "OK":
            return False
        ts = snapshot.get("timestamp_epoch")
        if ts is None:
            return False
        try:
            ts_f = float(ts)
        except (TypeError, ValueError):
            return False
        if self._last_ts is not None and abs(ts_f - self._last_ts) < 1e-6:
            return False
        put_l = _to_lakhs(snapshot.get("oi_change_pe"))
        call_l = _to_lakhs(snapshot.get("oi_change_ce"))
        if put_l is None or call_l is None:
            return False
        self._reset_session_if_needed(ts_f)
        pe_ce_day = put_l - call_l
        fut_l = fut_oi_chg_day if fut_oi_chg_day is not None else snapshot.get("fut_oi_chg_day_lakhs")
        if fut_l is not None:
            try:
                fut_l = float(fut_l)
                if not math.isfinite(fut_l):
                    fut_l = None
            except (TypeError, ValueError):
                fut_l = None
        pcr = snapshot.get("pcr_total_oi")
        try:
            pcr_f = float(pcr) if pcr is not None else None
            if pcr_f is not None and not math.isfinite(pcr_f):
                pcr_f = None
        except (TypeError, ValueError):
            pcr_f = None
        put_d = call_d = pe_ce_d = 0.0
        if self._samples:
            prev = self._samples[-1]
            put_d = put_l - prev.put_oi_chg_day
            call_d = call_l - prev.call_oi_chg_day
            pe_ce_d = put_d - call_d
        row = PeCePoll(
            ts=ts_f,
            put_oi_chg_day=put_l,
            call_oi_chg_day=call_l,
            pe_ce_day=pe_ce_day,
            pcr_total=pcr_f,
            fut_oi_chg_day=fut_l,
            pe_ce_delta_last=pe_ce_d,
            put_delta_last=put_d,
            call_delta_last=call_d,
        )
        self._samples.append(row)
        self._last_ts = ts_f
        self._save_state()
        return True

    def _samples_up_to(self, now_ts: float) -> List[PeCePoll]:
        return [s for s in self._samples if s.ts <= now_ts + 1e-6]

    def _window_sums(self, now_ts: float, window_sec: float) -> Dict[str, float]:
        cutoff = now_ts - window_sec
        pe_ce = put_s = call_s = 0.0
        for s in self._samples_up_to(now_ts):
            if s.ts >= cutoff:
                pe_ce += s.pe_ce_delta_last
                put_s += s.put_delta_last
                call_s += s.call_delta_last
        return {
            "pe_ce_sum": round(pe_ce, 4),
            "put_sum": round(put_s, 4),
            "call_sum": round(call_s, 4),
        }

    def _streaks(self, now_ts: float) -> Dict[str, int]:
        neg = pos = 0
        for s in reversed(self._samples_up_to(now_ts)):
            d = s.pe_ce_delta_last
            if d < 0:
                if pos > 0:
                    break
                neg += 1
            elif d > 0:
                if neg > 0:
                    break
                pos += 1
            else:
                break
        return {"neg_streak_polls": neg, "pos_streak_polls": pos}

    def public_dict(self, now_ts: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now_ts is None else float(now_ts)
        eligible = self._samples_up_to(now)
        last = eligible[-1] if eligible else None
        age = max(0.0, now - last.ts) if last else None
        w5 = self._window_sums(now, 300.0)
        w10 = self._window_sums(now, 600.0)
        streaks = self._streaks(now)
        state = _state_label(
            w5["pe_ce_sum"],
            streaks["neg_streak_polls"],
            streaks["pos_streak_polls"],
            bear_5m=self.bearish_5m_lakhs,
            bull_5m=self.bullish_5m_lakhs,
            streak_n=self.streak_polls,
        )
        blocked = False
        if self.mode not in ("log_only", "log-only", "off", "disabled"):
            blocked = state in ("BEARISH_ROLLOVER", "BULLISH_FLOW")
        return {
            "source": "8510 Local OI",
            "mode": self.mode,
            "blocked": blocked,
            "state": state,
            "age_seconds": round(age, 1) if age is not None else None,
            "timestamp_epoch": last.ts if last else None,
            "pe_ce_delta_last": round(last.pe_ce_delta_last, 4) if last else None,
            "pe_ce_day": round(last.pe_ce_day, 4) if last else None,
            "pe_ce_5m_sum": w5["pe_ce_sum"],
            "pe_ce_10m_sum": w10["pe_ce_sum"],
            "put_5m_sum": w5["put_sum"],
            "call_5m_sum": w5["call_sum"],
            "neg_streak_polls": streaks["neg_streak_polls"],
            "pos_streak_polls": streaks["pos_streak_polls"],
            "fut_oi_day": round(last.fut_oi_chg_day, 4) if last and last.fut_oi_chg_day is not None else None,
            "pcr_total": last.pcr_total if last else None,
            "poll_count": len(eligible),
            "session_day": self._session_day,
        }


def ingest_dhan_oi_snapshot(snapshot: Dict[str, Any], **kwargs: Any) -> bool:
    return get_pece_momentum_tracker().ingest_snapshot(snapshot, **kwargs)


def get_pece_momentum_tracker(cfg: Optional[Dict[str, Any]] = None) -> PeCeMomentumTracker:
    global _GLOBAL_TRACKER
    if _GLOBAL_TRACKER is None:
        _GLOBAL_TRACKER = PeCeMomentumTracker(cfg)
    return _GLOBAL_TRACKER


def bind_pece_momentum_tracker(cfg: Optional[Dict[str, Any]] = None) -> PeCeMomentumTracker:
    """Create/reuse singleton (8510 backend startup)."""
    global _GLOBAL_TRACKER
    if _GLOBAL_TRACKER is None:
        _GLOBAL_TRACKER = PeCeMomentumTracker(cfg)
    return _GLOBAL_TRACKER


_GLOBAL_TRACKER: Optional[PeCeMomentumTracker] = None


def _hm_ts(day: str, hm: str) -> float:
    hh, mm = [int(x) for x in hm.split(":")[:2]]
    return datetime.fromisoformat(f"{day}T{hh:02d}:{mm:02d}:00").replace(tzinfo=IST).timestamp()


def snapshot_from_day_cumulative(
    day: str,
    hm: str,
    put_lakh: float,
    call_lakh: float,
    *,
    pcr: float = 1.05,
    fut_lakh: Optional[float] = None,
) -> Dict[str, Any]:
    """Test helper: build classify_chain-shaped cumulative day snapshot."""
    ts = _hm_ts(day, hm)
    return {
        "status": "OK",
        "available": True,
        "oi_change_pe": put_lakh * LAKHS,
        "oi_change_ce": call_lakh * LAKHS,
        "pcr_total_oi": pcr,
        "timestamp_epoch": ts,
        "fut_oi_chg_day_lakhs": fut_lakh,
    }