"""Daily in-memory + file cache for Dhan POST /optionchain/expirylist (shared 8510/8600)."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from analyst.dhan_cross_process_pace_8510 import (
    MIN_OPTIONCHAIN_GAP_SEC,
    pace_dir,
    paced_dhan_request,
)

IST = ZoneInfo("Asia/Kolkata")
_DEFAULT_SCRIP = 13
_DEFAULT_SEG = "IDX_I"
_MEM: dict[str, List[str]] = {}
_BAD_EXPIRY_UNTIL_MONO: dict[str, float] = {}
OPTIONCHAIN_BAD_EXPIRY_COOLDOWN_SEC = 10.0


def ist_session_day() -> str:
    return datetime.now(IST).date().isoformat()


def filter_expiries_for_session(expiries: List[str], session_day: str) -> List[str]:
    """Drop calendar dates strictly before IST session_day (YYYY-MM-DD)."""
    floor = str(session_day or ist_session_day())
    out: List[str] = []
    for raw in expiries or []:
        s = str(raw).strip()[:10]
        if len(s) == 10 and s >= floor:
            out.append(s)
    return sorted(set(out))


def _cache_key(day: str, scrip: int, seg: str) -> str:
    return f"{day}|{int(scrip)}|{str(seg)}"


def _file_path(day: str, scrip: int, seg: str) -> str:
    safe_seg = str(seg).replace("/", "_")
    return str(pace_dir() / f"expirylist_{day}_{int(scrip)}_{safe_seg}.json")


def _legacy_file_path(day: str) -> str:
    return str(pace_dir() / f"expirylist_{day}.json")


def get_cached_expirylist(
    scrip: int = _DEFAULT_SCRIP,
    seg: str = _DEFAULT_SEG,
    *,
    session_day: Optional[str] = None,
) -> Optional[List[str]]:
    day = str(session_day or ist_session_day())
    key = _cache_key(day, scrip, seg)
    if key in _MEM:
        filtered = filter_expiries_for_session(_MEM[key], day)
        if filtered:
            return list(filtered)
        _MEM.pop(key, None)
    for path in (_file_path(day, scrip, seg),):
        exps = _read_file(path, day)
        exps = filter_expiries_for_session(exps or [], day)
        if exps:
            _MEM[key] = list(exps)
            return exps
    if int(scrip) == _DEFAULT_SCRIP and str(seg) == _DEFAULT_SEG:
        exps = _read_file(_legacy_file_path(day), day)
        exps = filter_expiries_for_session(exps or [], day)
        if exps:
            _MEM[key] = list(exps)
            return exps
    return None


def store_expirylist(
    expiries: List[str],
    *,
    scrip: int = _DEFAULT_SCRIP,
    seg: str = _DEFAULT_SEG,
    session_day: Optional[str] = None,
) -> None:
    day = str(session_day or ist_session_day())
    key = _cache_key(day, scrip, seg)
    exps = filter_expiries_for_session(list(expiries or []), day)
    if not exps:
        _MEM.pop(key, None)
        return
    _MEM[key] = exps
    payload = {"day": day, "scrip": int(scrip), "seg": str(seg), "expiries": exps, "saved_wall": time.time()}
    path_obj = Path(_file_path(day, scrip, seg))
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    path_obj.write_text(json.dumps(payload), encoding="utf-8")


def _read_file(path: str, day: str) -> Optional[List[str]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if str(data.get("day")) != day:
            return None
        ex = data.get("expiries")
        if isinstance(ex, list) and ex:
            return [str(x) for x in ex]
    except Exception:
        return None
    return None


def fetch_expirylist_sync(
    post_fn: Callable[[], Tuple[int, dict]],
    *,
    scrip: int = _DEFAULT_SCRIP,
    seg: str = _DEFAULT_SEG,
    session_day: Optional[str] = None,
) -> List[str]:
    """post_fn performs the HTTP POST (status_code, parsed_json). One call per (day, scrip, seg)."""
    cached = get_cached_expirylist(scrip, seg, session_day=session_day)
    if cached:
        return cached
    with paced_dhan_request("optionchain", MIN_OPTIONCHAIN_GAP_SEC):
        status, body = post_fn()
    if int(status) == 429:
        from analyst.dhan_cross_process_pace_8510 import note_dhan_rate_limited

        note_dhan_rate_limited("optionchain")
        raise RuntimeError("Dhan expirylist rate limited (429)")
    if int(status) != 200:
        raise RuntimeError(f"Dhan expirylist HTTP {status}")
    day = str(session_day or ist_session_day())
    exps = filter_expiries_for_session(list((body or {}).get("data") or []), day)
    if exps:
        store_expirylist(exps, scrip=scrip, seg=seg, session_day=day)
        from analyst.dhan_cross_process_pace_8510 import note_dhan_request_success

        note_dhan_request_success("optionchain")
    return exps


def optionchain_expiry_in_cooldown(expiry: str) -> bool:
    key = str(expiry or "").strip()
    if not key:
        return False
    until = float(_BAD_EXPIRY_UNTIL_MONO.get(key) or 0.0)
    if until > time.monotonic():
        return True
    _BAD_EXPIRY_UNTIL_MONO.pop(key, None)
    return False


def mark_optionchain_expiry_bad(
    expiry: str,
    cooldown_sec: float = OPTIONCHAIN_BAD_EXPIRY_COOLDOWN_SEC,
) -> None:
    key = str(expiry or "").strip()
    if key:
        _BAD_EXPIRY_UNTIL_MONO[key] = time.monotonic() + float(cooldown_sec)


def fetch_optionchain_sync(
    post_fn: Callable[[], Tuple[int, dict]],
    *,
    expiry: Optional[str] = None,
) -> dict:
    """Paced POST /optionchain; post_fn returns (status, body)."""
    exp_key = str(expiry or "").strip()
    if exp_key and optionchain_expiry_in_cooldown(exp_key):
        raise RuntimeError(f"Dhan optionchain expiry {exp_key} in 400 cooldown")
    with paced_dhan_request("optionchain", MIN_OPTIONCHAIN_GAP_SEC):
        status, body = post_fn()
    if int(status) == 429:
        from analyst.dhan_cross_process_pace_8510 import note_dhan_rate_limited

        note_dhan_rate_limited("optionchain")
        raise RuntimeError("Dhan optionchain rate limited (429)")
    if int(status) == 400 and exp_key:
        mark_optionchain_expiry_bad(exp_key)
    if int(status) != 200:
        raise RuntimeError(f"Dhan optionchain HTTP {status}")
    from analyst.dhan_cross_process_pace_8510 import note_dhan_request_success

    note_dhan_request_success("optionchain")
    return body if isinstance(body, dict) else {}


def clear_expirylist_cache_for_tests() -> None:
    _MEM.clear()
    _BAD_EXPIRY_UNTIL_MONO.clear()