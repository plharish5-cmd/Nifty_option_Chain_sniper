"""Cross-process Dhan API pacing for 8510 + 8600 (same account)."""
from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACE_DIR = ROOT / "data" / "dhan_pace"

MIN_MARKETFEED_GAP_SEC = 1.15
MIN_CHARTS_INTRADAY_GAP_SEC = 0.25
MIN_OPTIONCHAIN_GAP_SEC = 3.2
EXPIRYLIST_CACHE_TTL_SEC = 6 * 3600.0


def pace_dir() -> Path:
    raw = os.environ.get("DHAN_PACE_DIR", "").strip()
    d = Path(raw) if raw else DEFAULT_PACE_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pace_path(name: str) -> Path:
    return pace_dir() / name


def _lock_path(name: str) -> Path:
    return pace_dir() / f"{name}.lock"


@contextmanager
def _exclusive_pace_lock(lock_name: str) -> Iterator[None]:
    path = _lock_path(lock_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _read_last_sent(path: Path) -> float:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return float(data.get("last_mono") or 0.0)
    except Exception:
        return 0.0


def _write_last_sent(path: Path) -> None:
    path.write_text(
        json.dumps({"last_mono": time.monotonic(), "wall": time.time()}),
        encoding="utf-8",
    )


def _wait_pace_slot(path: Path, lock_name: str, min_gap: float) -> None:
    with _exclusive_pace_lock(lock_name):
        last = _read_last_sent(path)
        gap = float(min_gap) - (time.monotonic() - last)
        if gap > 0:
            time.sleep(gap)
        _write_last_sent(path)


def wait_marketfeed_slot(min_gap: float = MIN_MARKETFEED_GAP_SEC) -> None:
    """Block until >= min_gap since any process last hit /marketfeed/* (ltp/quote/ohlc)."""
    path = _pace_path("marketfeed_quote_ltp.json")
    _wait_pace_slot(path, "marketfeed", float(min_gap))


def wait_charts_intraday_slot(min_gap: float = MIN_CHARTS_INTRADAY_GAP_SEC) -> None:
    """Separate budget for POST /charts/intraday (startup bursts)."""
    path = _pace_path("charts_intraday.json")
    _wait_pace_slot(path, "charts_intraday", float(min_gap))


def wait_optionchain_slot(min_gap: float = MIN_OPTIONCHAIN_GAP_SEC) -> None:
    path = _pace_path("optionchain.json")
    _wait_pace_slot(path, "optionchain", float(min_gap))


def cache_expirylist(session_day: str, expiries: list) -> None:
    path = _pace_path(f"expirylist_{session_day}.json")
    path.write_text(
        json.dumps({"day": session_day, "expiries": list(expiries), "saved_mono": time.monotonic()}),
        encoding="utf-8",
    )


def load_cached_expirylist(session_day: str, *, max_age_sec: float = EXPIRYLIST_CACHE_TTL_SEC) -> Optional[list]:
    path = _pace_path(f"expirylist_{session_day}.json")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if str(data.get("day")) != session_day:
            return None
        if (time.monotonic() - float(data.get("saved_mono") or 0.0)) > float(max_age_sec):
            return None
        ex = data.get("expiries")
        return list(ex) if isinstance(ex, list) and ex else None
    except Exception:
        return None


def reset_pace_state_for_tests() -> None:
    d = pace_dir()
    for p in list(d.glob("*.json")) + list(d.glob("*.lock")):
        try:
            p.unlink()
        except OSError:
            pass