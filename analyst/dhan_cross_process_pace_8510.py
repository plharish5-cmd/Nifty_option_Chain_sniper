"""Cross-process Dhan API pacing for 8510 + 8600 (same account).

Spacing is measured from **post-response** completion (last_mono in finally), not
from the moment the HTTP call starts, so slow responses cannot let the next
caller fire 22–962 ms later.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import AsyncIterator, Iterator, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACE_DIR = ROOT / "data" / "dhan_pace"

MIN_MARKETFEED_GAP_SEC = 1.25
MIN_CHARTS_INTRADAY_GAP_SEC = 0.25
MIN_OPTIONCHAIN_GAP_SEC = 3.6
MARKETFEED_429_BACKOFF_SEC = 2.5
OPTIONCHAIN_429_BACKOFF_SEC = 6.0
EXPIRYLIST_CACHE_TTL_SEC = 6 * 3600.0
IN_FLIGHT_TTL_SEC = 20.0
MONO_SKEW_TOLERANCE_SEC = 1.0

_DEFAULT_GAPS = {
    "marketfeed": MIN_MARKETFEED_GAP_SEC,
    "optionchain": MIN_OPTIONCHAIN_GAP_SEC,
    "charts_intraday": MIN_CHARTS_INTRADAY_GAP_SEC,
}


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


def _state_path(bucket: str) -> Path:
    return _pace_path(f"{bucket}.json")


def _empty_state() -> dict:
    return {
        "last_complete_wall": 0.0,
        "backoff_until_wall": 0.0,
        "in_flight": 0,
        "in_flight_since_wall": 0.0,
        "consecutive_429": 0,
    }


def normalize_pace_state(data: dict) -> dict:
    """Sanitize persisted pace JSON (reboot mono skew + stale in_flight)."""
    now_mono = time.monotonic()
    now_wall = time.time()
    lcm = float(data.get("last_complete_mono") or data.get("last_mono") or 0.0)
    bum = float(data.get("backoff_until_mono") or 0.0)
    if lcm > now_mono + MONO_SKEW_TOLERANCE_SEC or bum > now_mono + MONO_SKEW_TOLERANCE_SEC:
        lcm = 0.0
        bum = 0.0

    lcw = float(data.get("last_complete_wall") or 0.0)
    buw = float(data.get("backoff_until_wall") or 0.0)
    if lcw <= 0.0 and lcm > 0.0 and lcm <= now_mono:
        lcw = now_wall - (now_mono - lcm)
    if buw <= 0.0 and bum > 0.0 and bum <= now_mono:
        buw = now_wall - (now_mono - bum)

    in_flight = int(data.get("in_flight") or 0)
    since_wall = float(data.get("in_flight_since_wall") or 0.0)
    since_mono = float(data.get("in_flight_since_mono") or 0.0)
    if since_wall <= 0.0 and since_mono > 0.0:
        if since_mono > now_mono + MONO_SKEW_TOLERANCE_SEC:
            since_wall = 0.0
        elif since_mono <= now_mono:
            since_wall = now_wall - (now_mono - since_mono)
    if in_flight and since_wall > 0.0 and (now_wall - since_wall) > IN_FLIGHT_TTL_SEC:
        in_flight = 0
        since_wall = 0.0

    return {
        "last_complete_wall": max(0.0, lcw),
        "backoff_until_wall": max(0.0, buw),
        "in_flight": in_flight,
        "in_flight_since_wall": max(0.0, since_wall) if in_flight else 0.0,
        "consecutive_429": int(data.get("consecutive_429") or 0),
    }


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return normalize_pace_state(data if isinstance(data, dict) else {})
    except Exception:
        return _empty_state()


def _save_state(path: Path, state: dict) -> None:
    now_wall = time.time()
    now_mono = time.monotonic()
    path.write_text(
        json.dumps(
            {
                "last_complete_wall": float(state.get("last_complete_wall") or 0.0),
                "backoff_until_wall": float(state.get("backoff_until_wall") or 0.0),
                "in_flight": int(state.get("in_flight") or 0),
                "in_flight_since_wall": float(state.get("in_flight_since_wall") or 0.0),
                "last_complete_mono": now_mono,
                "backoff_until_mono": float(state.get("backoff_until_mono") or 0.0),
                "in_flight_since_mono": float(state.get("in_flight_since_mono") or 0.0)
                if int(state.get("in_flight") or 0)
                else 0.0,
                "consecutive_429": int(state.get("consecutive_429") or 0),
                "wall": now_wall,
            }
        ),
        encoding="utf-8",
    )


def _default_gap(bucket: str) -> float:
    return float(_DEFAULT_GAPS.get(bucket, MIN_MARKETFEED_GAP_SEC))


def bucket_for_dhan_path(path: str) -> Tuple[str, float]:
    p = str(path or "").lower()
    if "optionchain" in p:
        return "optionchain", MIN_OPTIONCHAIN_GAP_SEC
    if "marketfeed" in p:
        return "marketfeed", MIN_MARKETFEED_GAP_SEC
    if "charts/intraday" in p:
        return "charts_intraday", MIN_CHARTS_INTRADAY_GAP_SEC
    return "marketfeed", MIN_MARKETFEED_GAP_SEC


def _acquire_slot(path: Path, lock_name: str, min_gap: float) -> None:
    deadline = time.monotonic() + 180.0
    while time.monotonic() < deadline:
        wait_s = 0.0
        with _exclusive_pace_lock(lock_name):
            st = _load_state(path)
            now_wall = time.time()
            if int(st.get("in_flight") or 0):
                wait_s = 0.02
            elif now_wall < float(st.get("backoff_until_wall") or 0.0):
                wait_s = min(0.05, float(st["backoff_until_wall"]) - now_wall)
            else:
                gap = float(min_gap) - (now_wall - float(st.get("last_complete_wall") or 0.0))
                if gap > 0:
                    wait_s = gap
                else:
                    st["in_flight"] = 1
                    st["in_flight_since_wall"] = now_wall
                    _save_state(path, st)
                    return
        if wait_s > 0:
            time.sleep(wait_s)
            continue
    with _exclusive_pace_lock(lock_name):
        st = _load_state(path)
        st["in_flight"] = 1
        st["in_flight_since_wall"] = time.time()
        _save_state(path, st)


def _release_slot(path: Path, lock_name: str) -> None:
    with _exclusive_pace_lock(lock_name):
        st = _load_state(path)
        st["last_complete_wall"] = time.time()
        st["in_flight"] = 0
        st["in_flight_since_wall"] = 0.0
        _save_state(path, st)


def backoff_seconds_for_consecutive_429(bucket: str, consecutive_429: int) -> float:
    """Bounded exponential ladder after repeated 429s (1-based streak count)."""
    n = max(1, int(consecutive_429))
    if bucket == "optionchain":
        ladder = [OPTIONCHAIN_429_BACKOFF_SEC, 12.0, 24.0, 30.0]
        cap = 30.0
    elif bucket == "marketfeed":
        ladder = [MARKETFEED_429_BACKOFF_SEC, 5.0, 10.0, 20.0]
        cap = 20.0
    else:
        ladder = [2.0, 4.0, 8.0]
        cap = 16.0
    idx = min(n - 1, len(ladder) - 1)
    return min(cap, float(ladder[idx]))


def note_dhan_rate_limited(bucket: str, *, status_code: int = 429) -> None:
    if int(status_code) != 429:
        return
    path = _state_path(bucket)
    with _exclusive_pace_lock(bucket):
        st = _load_state(path)
        streak = int(st.get("consecutive_429") or 0) + 1
        st["consecutive_429"] = streak
        extra = backoff_seconds_for_consecutive_429(bucket, streak)
        until = time.time() + float(extra)
        st["backoff_until_wall"] = max(float(st.get("backoff_until_wall") or 0.0), until)
        _save_state(path, st)


def note_dhan_request_success(bucket: str) -> None:
    """Reset consecutive 429 streak after a completed 200 OK on this bucket."""
    path = _state_path(bucket)
    with _exclusive_pace_lock(bucket):
        st = _load_state(path)
        if int(st.get("consecutive_429") or 0) == 0:
            return
        st["consecutive_429"] = 0
        # Next 429 after a 200 should ladder from step 1, not inherit an escalated wall.
        st["backoff_until_wall"] = 0.0
        _save_state(path, st)


@contextmanager
def paced_dhan_request(bucket: str, min_gap_sec: Optional[float] = None) -> Iterator[None]:
    """Cross-process slot: wait (pre), run HTTP inside, stamp complete in finally."""
    gap = float(min_gap_sec) if min_gap_sec is not None else _default_gap(bucket)
    path = _state_path(bucket)
    _acquire_slot(path, bucket, gap)
    try:
        yield
    finally:
        _release_slot(path, bucket)


@asynccontextmanager
async def paced_dhan_request_async(bucket: str, min_gap_sec: Optional[float] = None) -> AsyncIterator[None]:
    loop = asyncio.get_running_loop()
    gap = float(min_gap_sec) if min_gap_sec is not None else _default_gap(bucket)
    path = _state_path(bucket)

    await loop.run_in_executor(None, _acquire_slot, path, bucket, gap)
    try:
        yield
    finally:
        await loop.run_in_executor(None, _release_slot, path, bucket)


def wait_marketfeed_slot(min_gap: float = MIN_MARKETFEED_GAP_SEC) -> None:
    """Deprecated pre-only wait — prefer paced_dhan_request around the HTTP call."""
    path = _state_path("marketfeed")
    _acquire_slot(path, "marketfeed", float(min_gap))
    _release_slot(path, "marketfeed")


def wait_charts_intraday_slot(min_gap: float = MIN_CHARTS_INTRADAY_GAP_SEC) -> None:
    path = _state_path("charts_intraday")
    _acquire_slot(path, "charts_intraday", float(min_gap))
    _release_slot(path, "charts_intraday")


def wait_optionchain_slot(min_gap: float = MIN_OPTIONCHAIN_GAP_SEC) -> None:
    path = _state_path("optionchain")
    _acquire_slot(path, "optionchain", float(min_gap))
    _release_slot(path, "optionchain")


def cache_expirylist(session_day: str, expiries: list) -> None:
    from analyst.dhan_expirylist_cache_8510 import store_expirylist

    store_expirylist(list(expiries), session_day=session_day)


def load_cached_expirylist(session_day: str, *, max_age_sec: float = EXPIRYLIST_CACHE_TTL_SEC) -> Optional[list]:
    del max_age_sec  # daily session cache — no mono TTL for same IST day
    from analyst.dhan_expirylist_cache_8510 import get_cached_expirylist

    return get_cached_expirylist(session_day=session_day)


def reset_pace_state_for_tests() -> None:
    d = pace_dir()
    for p in list(d.glob("*.json")) + list(d.glob("*.lock")):
        try:
            p.unlink()
        except OSError:
            pass