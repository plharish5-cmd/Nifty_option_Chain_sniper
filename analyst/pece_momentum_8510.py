"""8510 local PE-CE momentum — StockMojo-parity fields, CUSUM, regime gates (log_only default)."""
from __future__ import annotations

import csv
import json
import logging
import math
import os
import tempfile
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional
from zoneinfo import ZoneInfo

from analyst.pece_momentum_classifier_8510 import (
    classify_opt_state,
    ema5,
    fut_quadrant,
    ols_slope,
    update_cusum,
)

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_PATH = ROOT / "data" / "terminal8510" / "pece_momentum_state.json"
CSV_DIR = ROOT / "data" / "terminal8510" / "pece_logs"

LAKHS = 100_000.0
DEFAULT_CFG: Dict[str, Any] = {
    "mode": "log_only",
    "scope": "prototype_and_stage2",
    "max_age_sec": 180,
    "block_on_top_warn": False,
    "max_samples": 480,
    "bearish_5m_lakhs": -10.0,
    "bullish_5m_lakhs": 10.0,
    "streak_polls": 5,
    "strikes_each_side": None,
    "lot_size": 65,
    "persist": True,
    "csv_export": True,
    "cusum_cap": 12.0,
    "cusum_decay": 0.35,
}

CSV_HEADER = [
    "Time",
    "Put OI Change (Day)",
    "Put OI Change",
    "Call OI Change (Day)",
    "Call OI Change",
    "PE-CE OI Change (Day)",
    "PE-CE OI Change",
    "PE-CE Bar Change (Day)",
    "PE-CE Bar Change",
    "PCR Total",
    "Future LTP",
    "Future OI Change (Day)",
]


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
    put_bar_chg: float
    call_bar_chg: float
    pe_ce_bar_chg: float
    oi_pcr: Optional[float]
    vol_pcr: Optional[float]
    fut_ltp: Optional[float]
    fut_oi_day: Optional[float]
    pcr_total: Optional[float]
    pe_ce_delta_last: float = 0.0
    put_delta_last: float = 0.0
    call_delta_last: float = 0.0
    fut_ltp_prev: Optional[float] = None


class PeCeMomentumTracker:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None, state_path: Optional[Path] = None):
        merged = {**DEFAULT_CFG, **(cfg or {})}
        self.gate_cfg = dict(merged)
        self.mode = str(merged.get("mode") or "log_only").lower()
        self.max_samples = int(merged.get("max_samples") or 480)
        self.bearish_5m_lakhs = float(merged.get("bearish_5m_lakhs", -10.0))
        self.bullish_5m_lakhs = float(merged.get("bullish_5m_lakhs", 10.0))
        self.streak_polls = int(merged.get("streak_polls") or 5)
        self.strikes_each_side = merged.get("strikes_each_side")
        self.lot_size = int(merged.get("lot_size") or 65)
        self.persist = bool(merged.get("persist", True))
        self.csv_export = bool(merged.get("csv_export", True))
        self.cusum_cap = float(merged.get("cusum_cap") or 12.0)
        self.cusum_decay = float(merged.get("cusum_decay") or 0.35)
        self._path = Path(state_path or DEFAULT_STATE_PATH)
        self._session_day: Optional[str] = None
        self._samples: Deque[PeCePoll] = deque(maxlen=self.max_samples)
        self._last_ts: Optional[float] = None
        self._cusum_dn = 0.0
        self._cusum_up = 0.0
        self._open_pe_pace: Optional[float] = None
        self._open_pace_frozen = False
        self._load_state()

    def ingest_snapshot(self, snapshot: Dict[str, Any], *, fut_ctx: Optional[Dict[str, Any]] = None) -> bool:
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

        put_l = _to_lakhs(snapshot.get("oi_change_pe") or snapshot.get("put_oi_chg_day_raw"))
        call_l = _to_lakhs(snapshot.get("oi_change_ce") or snapshot.get("call_oi_chg_day_raw"))
        if put_l is None or call_l is None:
            return False

        self._reset_session_if_needed(ts_f)
        pe_ce_day = put_l - call_l
        oi_pcr = snapshot.get("oi_pcr") or snapshot.get("pcr_total_oi")
        vol_pcr = snapshot.get("vol_pcr")
        try:
            oi_pcr_f = float(oi_pcr) if oi_pcr is not None else None
            vol_pcr_f = float(vol_pcr) if vol_pcr is not None else None
        except (TypeError, ValueError):
            oi_pcr_f = vol_pcr_f = None

        put_d = call_d = pe_ce_d = 0.0
        bar_put = snapshot.get("put_bar_chg_lakhs")
        bar_call = snapshot.get("call_bar_chg_lakhs")
        if bar_put is not None and bar_call is not None:
            try:
                put_d = float(bar_put)
                call_d = float(bar_call)
                pe_ce_d = put_d - call_d
            except (TypeError, ValueError):
                put_d = call_d = pe_ce_d = 0.0
        elif self._samples:
            prev = self._samples[-1]
            put_d = put_l - prev.put_oi_chg_day
            call_d = call_l - prev.call_oi_chg_day
            pe_ce_d = put_d - call_d

        fut_ltp = fut_oi = None
        if fut_ctx:
            fut_ltp = fut_ctx.get("fut_ltp")
            fut_oi = fut_ctx.get("fut_oi_chg_day")
        fut_ltp_prev = self._samples[-1].fut_ltp if self._samples else None

        row = PeCePoll(
            ts=ts_f,
            put_oi_chg_day=put_l,
            call_oi_chg_day=call_l,
            pe_ce_day=pe_ce_day,
            put_bar_chg=put_d,
            call_bar_chg=call_d,
            pe_ce_bar_chg=pe_ce_d,
            oi_pcr=oi_pcr_f,
            vol_pcr=vol_pcr_f,
            fut_ltp=fut_ltp,
            fut_oi_day=fut_oi,
            pcr_total=oi_pcr_f,
            pe_ce_delta_last=pe_ce_d,
            put_delta_last=put_d,
            call_delta_last=call_d,
            fut_ltp_prev=fut_ltp_prev,
        )
        self._samples.append(row)
        self._last_ts = ts_f
        self._touch_open_pace(ts_f, put_d)
        m = self._metrics_at(ts_f)
        self._cusum_dn, self._cusum_up = m["cusum_dn"], m["cusum_up"]
        if self.csv_export:
            self._append_csv_row(row, ts_f)
        self._save_state()
        return True

    def _touch_open_pace(self, ts: float, put_bar: float) -> None:
        dt = datetime.fromtimestamp(ts, IST)
        hm = dt.hour * 60 + dt.minute
        open_start = 9 * 60 + 16
        open_end = 9 * 60 + 30
        if self._open_pace_frozen:
            return
        if hm < open_start:
            return
        if hm <= open_end:
            self._open_pe_pace = (self._open_pe_pace or 0.0) + put_bar
            return
        if self._open_pe_pace is None:
            self._open_pe_pace = 0.0
        self._open_pace_frozen = True

    def _reset_session_if_needed(self, ts: float) -> None:
        day = datetime.fromtimestamp(ts, IST).date().isoformat()
        if self._session_day != day:
            self._samples.clear()
            self._last_ts = None
            self._cusum_dn = self._cusum_up = 0.0
            self._open_pe_pace = None
            self._open_pace_frozen = False
        self._session_day = day

    def _samples_up_to(self, now_ts: float) -> List[PeCePoll]:
        return [s for s in self._samples if s.ts <= now_ts + 1e-6]

    def _window_sums(self, now_ts: float, window_sec: float) -> Dict[str, float]:
        cutoff = now_ts - window_sec
        pe_ce = put_s = call_s = 0.0
        for s in self._samples_up_to(now_ts):
            if s.ts >= cutoff:
                pe_ce += s.put_delta_last - s.call_delta_last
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

    def _metrics_at(self, now_ts: float) -> Dict[str, Any]:
        w5 = self._window_sums(now_ts, 300.0)
        w10 = self._window_sums(now_ts, 600.0)
        streaks = self._streaks(now_ts)
        eligible = self._samples_up_to(now_ts)
        last = eligible[-1] if eligible else None
        xs, ys = [], []
        cutoff10 = now_ts - 600.0
        for s in eligible:
            if s.ts >= cutoff10:
                xs.append(s.ts - cutoff10)
                ys.append(s.put_delta_last)
        slope = ols_slope(xs, ys)
        ema_vals = [s.put_delta_last for s in eligible[-8:]]
        fut_px_d = 0.0
        fut_oi_d = 0.0
        if last and last.fut_ltp is not None and last.fut_ltp_prev is not None:
            fut_px_d = float(last.fut_ltp) - float(last.fut_ltp_prev)
        w5f = self._window_fut(now_ts, 300.0)
        fut_oi_d = w5f.get("oi_delta", 0.0)
        quad = fut_quadrant(fut_px_d, fut_oi_d)
        cdn, cup = self._cusum_through(now_ts)
        return {
            "pe_5m": w5["put_sum"],
            "ce_5m": w5["call_sum"],
            "net_5m": w5["pe_ce_sum"],
            "pe_10m": w10["put_sum"],
            "ce_10m": w10["call_sum"],
            "net_10m": w10["pe_ce_sum"],
            "pe_ce_delta_last": last.pe_ce_delta_last if last else 0.0,
            "neg_streak_polls": streaks["neg_streak_polls"],
            "cusum_dn": cdn,
            "cusum_up": cup,
            "open_pe_pace": self._open_pe_pace or 0.0,
            "pe_10m_ols_slope": slope,
            "ema5_pe": ema5(ema_vals),
            "fut_quadrant": quad,
        }

    def _cusum_through(self, now_ts: float) -> tuple:
        cdn, cup = 0.0, 0.0
        for s in self._samples_up_to(now_ts):
            w5 = self._window_sums(s.ts, 300.0)
            cdn, cup = update_cusum(
                cdn,
                cup,
                float(w5["pe_ce_sum"]),
                net_bar=float(s.pe_ce_delta_last),
                cap=self.cusum_cap,
                decay=self.cusum_decay,
            )
        return cdn, cup

    def _window_fut(self, now_ts: float, window_sec: float) -> Dict[str, float]:
        cutoff = now_ts - window_sec
        oi_d = 0.0
        prev = None
        for s in self._samples_up_to(now_ts):
            if s.ts < cutoff:
                prev = s
                continue
            if prev and s.fut_oi_day is not None and prev.fut_oi_day is not None:
                oi_d += float(s.fut_oi_day) - float(prev.fut_oi_day)
            prev = s
        return {"oi_delta": oi_d}

    def public_dict(self, now_ts: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now_ts is None else float(now_ts)
        eligible = self._samples_up_to(now)
        last = eligible[-1] if eligible else None
        age = max(0.0, now - last.ts) if last else None
        m = self._metrics_at(now) if last else {}
        opt_state, buy_gate, sell_gate, reason = (
            classify_opt_state(m) if last else ("NEUTRAL_OR_FADING", "ALLOW", "ALLOW", "No polls yet")
        )
        w5 = self._window_sums(now, 300.0)
        streaks = self._streaks(now)
        legacy_state = self._legacy_state(w5["pe_ce_sum"], streaks)
        blocked = False
        if self.mode not in ("log_only", "log-only", "off", "disabled"):
            blocked = buy_gate == "BLOCK" or sell_gate == "BLOCK"
        return {
            "source": "8510 Local OI",
            "mode": self.mode,
            "scope": self.gate_cfg.get("scope"),
            "blocked": blocked,
            "blocks_trade": False,
            "state": legacy_state,
            "opt_state": opt_state,
            "buy_gate": buy_gate,
            "sell_gate": sell_gate,
            "reason": reason,
            "age_seconds": round(age, 1) if age is not None else None,
            "timestamp_epoch": last.ts if last else None,
            "pe_ce_delta_last": round(last.pe_ce_delta_last, 4) if last else None,
            "pe_ce_day": round(last.pe_ce_day, 4) if last else None,
            "put_bar_chg": round(last.put_bar_chg, 4) if last else None,
            "call_bar_chg": round(last.call_bar_chg, 4) if last else None,
            "pe_ce_bar_chg": round(last.pe_ce_bar_chg, 4) if last else None,
            "pe_ce_5m_sum": w5["pe_ce_sum"],
            "pe_ce_10m_sum": self._window_sums(now, 600.0)["pe_ce_sum"],
            "put_5m_sum": w5["put_sum"],
            "call_5m_sum": w5["call_sum"],
            "pe_5m": m.get("pe_5m"),
            "ce_5m": m.get("ce_5m"),
            "net_5m": m.get("net_5m"),
            "pe_10m": m.get("pe_10m"),
            "ce_10m": m.get("ce_10m"),
            "net_10m": m.get("net_10m"),
            "ema5_pe": m.get("ema5_pe"),
            "pe_10m_ols_slope": m.get("pe_10m_ols_slope"),
            "open_pe_pace": m.get("open_pe_pace"),
            "fut_quadrant": m.get("fut_quadrant"),
            "cusum_dn": m.get("cusum_dn"),
            "cusum_up": m.get("cusum_up"),
            "neg_streak_polls": streaks["neg_streak_polls"],
            "pos_streak_polls": streaks["pos_streak_polls"],
            "fut_oi_day": round(last.fut_oi_day, 4) if last and last.fut_oi_day is not None else None,
            "fut_ltp": last.fut_ltp if last else None,
            "oi_pcr": last.oi_pcr if last else None,
            "vol_pcr": last.vol_pcr if last else None,
            "pcr_total": last.pcr_total if last else None,
            "poll_count": len(eligible),
            "session_day": self._session_day,
            "recent_rows": self._recent_table_rows(now, 12),
        }

    def _legacy_state(self, net5: float, streaks: Dict[str, int]) -> str:
        if net5 < self.bearish_5m_lakhs or streaks["neg_streak_polls"] >= self.streak_polls:
            return "BEARISH_ROLLOVER"
        if net5 < 0:
            return "CAUTION_BEAR"
        if net5 > self.bullish_5m_lakhs or streaks["pos_streak_polls"] >= self.streak_polls:
            return "BULLISH_FLOW"
        if net5 > 0:
            return "CAUTION_BULL"
        return "NEUTRAL"

    def _recent_table_rows(self, now_ts: float, n: int) -> List[Dict[str, Any]]:
        rows = []
        for s in self._samples_up_to(now_ts)[-n:]:
            t = datetime.fromtimestamp(s.ts, IST).strftime("%H:%M:%S")
            rows.append(
                {
                    "time": t,
                    "put_day": s.put_oi_chg_day,
                    "put_bar": s.put_bar_chg,
                    "call_day": s.call_oi_chg_day,
                    "call_bar": s.call_bar_chg,
                    "pe_ce_day": s.pe_ce_day,
                    "pe_ce_bar": s.pe_ce_bar_chg,
                    "oi_pcr": s.oi_pcr,
                    "fut_ltp": s.fut_ltp,
                    "fut_oi_day": s.fut_oi_day,
                }
            )
        return rows

    def _csv_path(self, day: str) -> Path:
        return CSV_DIR / f"PE_CE_NIFTY_{day}.csv"

    def _append_csv_row(self, row: PeCePoll, ts: float) -> None:
        day = datetime.fromtimestamp(ts, IST).date().isoformat()
        path = self._csv_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_header = not path.is_file()
        line = [
            datetime.fromtimestamp(ts, IST).strftime("%H:%M:%S"),
            f"{row.put_oi_chg_day:.4f}",
            f"{row.put_bar_chg:.4f}",
            f"{row.call_oi_chg_day:.4f}",
            f"{row.call_bar_chg:.4f}",
            f"{row.pe_ce_day:.4f}",
            f"{row.pe_ce_bar_chg:.4f}",
            f"{row.pe_ce_day:.4f}",
            f"{row.pe_ce_bar_chg:.4f}",
            f"{row.oi_pcr or 0:.4f}",
            f"{row.fut_ltp or 0:.2f}",
            f"{row.fut_oi_day or 0:.4f}",
        ]
        try:
            with open(path, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if write_header:
                    w.writerow(CSV_HEADER)
                w.writerow(line)
        except OSError as exc:
            log.debug("pece csv append skipped: %s", exc)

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
        self._cusum_dn = float(doc.get("cusum_dn") or 0)
        self._cusum_up = float(doc.get("cusum_up") or 0)
        self._open_pe_pace = doc.get("open_pe_pace")
        self._open_pace_frozen = bool(doc.get("open_pace_frozen"))

    def _save_state(self) -> None:
        if not self.persist or not self._session_day:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "session_day": self._session_day,
            "cusum_dn": self._cusum_dn,
            "cusum_up": self._cusum_up,
            "open_pe_pace": self._open_pe_pace,
            "open_pace_frozen": self._open_pace_frozen,
        }
        try:
            fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), prefix="pece_momentum_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, allow_nan=False)
            os.replace(tmp, self._path)
        except OSError as exc:
            log.debug("pece momentum state save skipped: %s", exc)


def ingest_dhan_oi_snapshot(snapshot: Dict[str, Any], **kwargs: Any) -> bool:
    return get_pece_momentum_tracker().ingest_snapshot(snapshot, **kwargs)


def get_pece_momentum_tracker(cfg: Optional[Dict[str, Any]] = None) -> PeCeMomentumTracker:
    global _GLOBAL_TRACKER
    if _GLOBAL_TRACKER is None:
        _GLOBAL_TRACKER = PeCeMomentumTracker(cfg)
    return _GLOBAL_TRACKER


def bind_pece_momentum_tracker(cfg: Optional[Dict[str, Any]] = None) -> PeCeMomentumTracker:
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
    fut_ltp: Optional[float] = None,
    oi_pcr: Optional[float] = None,
    vol_pcr: Optional[float] = None,
) -> Dict[str, Any]:
    ts = _hm_ts(day, hm)
    return {
        "status": "OK",
        "available": True,
        "oi_change_pe": put_lakh * LAKHS,
        "oi_change_ce": call_lakh * LAKHS,
        "pcr_total_oi": pcr,
        "oi_pcr": oi_pcr if oi_pcr is not None else pcr,
        "vol_pcr": vol_pcr,
        "timestamp_epoch": ts,
        "fut_oi_chg_day_lakhs": fut_lakh,
    }


def replay_csv_fixture(tracker: PeCeMomentumTracker, path: Path) -> None:
    """Replay StockMojo-style CSV into tracker (tests)."""
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        day = "2026-12-30"
        if "NIFTY_" in path.name:
            try:
                day = path.stem.split("_")[-1].replace(" (1)", "")
            except Exception:
                pass
        prev_put = prev_call = None
        prev_fut_ltp = None
        for r in reader:
            t = str(r.get("Time") or "").strip()
            if not t:
                continue
            put_d = float(str(r.get("Put OI Change (Day)") or "0").replace(",", ""))
            call_d = float(str(r.get("Call OI Change (Day)") or "0").replace(",", ""))
            put_bar = float(str(r.get("Put OI Change") or "0").replace(",", ""))
            call_bar = float(str(r.get("Call OI Change") or "0").replace(",", ""))
            snap = snapshot_from_day_cumulative(day, t[:5], put_d, call_d, pcr=float(r.get("PCR Total") or 1))
            snap["put_bar_chg_lakhs"] = put_bar
            snap["call_bar_chg_lakhs"] = call_bar
            fut_ltp = float(r.get("Future LTP") or 0) or None
            fut_oi = float(str(r.get("Future OI Change (Day)") or "0").replace(",", "") or 0)
            fut_ctx = {"fut_ltp": fut_ltp, "fut_oi_chg_day": fut_oi} if fut_ltp else None
            tracker.ingest_snapshot(snap, fut_ctx=fut_ctx)
            prev_put, prev_call = put_d, call_d
            prev_fut_ltp = fut_ltp