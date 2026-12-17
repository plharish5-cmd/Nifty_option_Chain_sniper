"""Cross-process Dhan API pacing for 8510 + 8600 (same account)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACE_DIR = ROOT / "data" / "dhan_pace"

MIN_MARKETFEED_GAP_SEC = 1.1
MIN_OPTIONCHAIN_GAP_SEC = 3.2
EXPIRYLIST_CACHE_TTL_SEC = 6 * 3600.0


def pace_dir() -> Path:
    raw = os.environ.get("DHAN_PACE_DIR", "").strip()
    d = Path(raw) if raw else DEFAULT_PACE_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pace_path(name: str) -> Path:
    return pace_dir() / name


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


def wait_marketfeed_slot(min_gap: float = MIN_MARKETFEED_GAP_SEC) -> None:
    """Block until >= min_gap since any process last hit /marketfeed/*."""
    path = _pace_path("marketfeed_quote_ltp.json")
    last = _read_last_sent(path)
    gap = float(min_gap) - (time.monotonic() - last)
    if gap > 0:
        time.sleep(gap)
    _write_last_sent(path)


def wait_optionchain_slot(min_gap: float = MIN_OPTIONCHAIN_GAP_SEC) -> None:
    path = _pace_path("optionchain.json")
    last = _read_last_sent(path)
    gap = float(min_gap) - (time.monotonic() - last)
    if gap > 0:
        time.sleep(gap)
    _write_last_sent(path)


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
    for p in d.glob("*.json"):
        try:
            p.unlink()
        except OSError:
            pass