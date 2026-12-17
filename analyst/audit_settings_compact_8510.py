"""Shrink repeated audit context payloads (settings hash vs full JSON)."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Mapping, MutableMapping, Optional, Set

FULL_SETTINGS_STAGES: Set[str] = frozenset(
    {"CANDIDATE", "ORDER_ACCEPTED", "ORDER_REJECTED", "TOUCH_BLOCKED"}
)


def settings_fingerprint(settings: Mapping[str, Any]) -> str:
    blob = json.dumps(settings, sort_keys=True, default=str, allow_nan=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def compact_selected_settings(
    backend: Any,
    context: MutableMapping[str, Any],
    settings: Mapping[str, Any],
    *,
    stage: str,
    store_key: str = "_audit_settings_fp_global",
) -> MutableMapping[str, Any]:
    """Omit full selected_settings when unchanged; always record hash."""
    fp = settings_fingerprint(settings)
    context["selected_settings_hash"] = fp
    prev = str((getattr(backend, "__dict__", {}).get(store_key)) or "")
    need_full = str(stage or "").upper() in FULL_SETTINGS_STAGES or fp != prev
    if need_full:
        context["selected_settings"] = dict(settings)
        backend.__dict__[store_key] = fp
    elif "selected_settings" in context:
        context.pop("selected_settings", None)
    return context


def expand_settings_in_audit_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Fill hash-only rows from any full snapshot in the same result page (id DESC safe).

    API reads use ORDER BY id DESC LIMIT N, so newer hash-only STATE rows often appear
    before the older row that still carries full selected_settings on the same page.
    """
    by_hash: Dict[str, Any] = {}
    for r in rows:
        ctx = r.get("context") or {}
        full = ctx.get("selected_settings")
        h = ctx.get("selected_settings_hash")
        if isinstance(full, dict) and h:
            by_hash[str(h)] = full

    out: List[Dict[str, Any]] = []
    for r in rows:
        row = dict(r)
        ctx = dict(row.get("context") or {})
        h = ctx.get("selected_settings_hash")
        if "selected_settings" not in ctx and h and str(h) in by_hash:
            ctx["selected_settings"] = by_hash[str(h)]
        row["context"] = ctx
        out.append(row)
    return out