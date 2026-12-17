#!/usr/bin/env python3
"""Dry-run by default: prune high-volume observability tables in ledger.sqlite3.

Never touches positions, orders, algo_execution_master, execution_provenance,
or desk state tables. Pass --execute to DELETE (off by default).
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
DEFAULT_DB = ROOT / "data" / "terminal8510" / "ledger.sqlite3"

PRESERVE_TABLES = frozenset(
    {
        "positions",
        "orders",
        "algo_execution_master",
        "execution_provenance",
        "paper_wallet",
        "dry_run_orders",
        "sqlite_sequence",
    }
)

# session_day / session_date retention (calendar days, inclusive of today)
DAY_RETENTION = {
    "strategy_decision_audit": 14,
    "trade_decision_audit": 14,
    "signal_observations": 14,
    "signal_desk8600": 14,
    "signal_oi_context": 14,
}

# dhan_oi_snapshots.ts is epoch seconds
OI_SNAPSHOT_RETENTION_DAYS = 7


def _cutoff_day(days: int) -> str:
    return (datetime.now(IST).date() - timedelta(days=int(days))).isoformat()


def _oi_cutoff_ts(days: int) -> float:
    d = datetime.now(IST).date() - timedelta(days=int(days))
    start = datetime(d.year, d.month, d.day, tzinfo=IST)
    return start.timestamp()


def plan_prune(db_path: Path) -> list[tuple[str, str, int]]:
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    plans: list[tuple[str, str, int]] = []
    with sqlite3.connect(db_path) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        for tbl, days in DAY_RETENTION.items():
            if tbl not in tables:
                continue
            if tbl in PRESERVE_TABLES:
                continue
            cutoff = _cutoff_day(days)
            if tbl.endswith("_audit"):
                n = conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE session_day < ?", (cutoff,)
                ).fetchone()[0]
                plans.append((tbl, f"session_day < {cutoff}", int(n or 0)))
            elif tbl.startswith("signal_"):
                col = "session_date"
                info = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")}
                if col not in info:
                    continue
                n = conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE {col} < ?", (cutoff,)
                ).fetchone()[0]
                plans.append((tbl, f"{col} < {cutoff}", int(n or 0)))
        if "dhan_oi_snapshots" in tables:
            ts_cut = _oi_cutoff_ts(OI_SNAPSHOT_RETENTION_DAYS)
            n = conn.execute(
                "SELECT COUNT(*) FROM dhan_oi_snapshots WHERE ts < ?", (ts_cut,)
            ).fetchone()[0]
            plans.append(
                (
                    "dhan_oi_snapshots",
                    f"ts < {ts_cut:.0f} (~{OI_SNAPSHOT_RETENTION_DAYS}d)",
                    int(n or 0),
                )
            )
    return plans


def execute_prune(db_path: Path, plans: list[tuple[str, str, int]]) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for tbl, where, _n in plans:
            if _n <= 0:
                continue
            if "session_day" in where:
                cutoff = where.split("<", 1)[1].strip()
                conn.execute(f"DELETE FROM {tbl} WHERE session_day < ?", (cutoff,))
            elif "session_date" in where:
                cutoff = where.split("<", 1)[1].strip()
                conn.execute(f"DELETE FROM {tbl} WHERE session_date < ?", (cutoff,))
            elif tbl == "dhan_oi_snapshots":
                ts_s = where.split("<", 1)[1].strip().split()[0]
                conn.execute("DELETE FROM dhan_oi_snapshots WHERE ts < ?", (float(ts_s),))
        conn.commit()


def main() -> int:
    p = argparse.ArgumentParser(description="Prune ledger.sqlite3 observability tables (dry-run default).")
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="Path to ledger.sqlite3")
    p.add_argument(
        "--execute",
        action="store_true",
        help="Apply DELETE (default is dry-run counts only).",
    )
    args = p.parse_args()
    db = args.db.expanduser().resolve()
    try:
        plans = plan_prune(db)
    except FileNotFoundError:
        print(f"DB not found: {db}", file=sys.stderr)
        return 1
    total = sum(n for _t, _w, n in plans)
    print(f"Ledger: {db} ({db.stat().st_size / (1024 * 1024):.2f} MiB)" if db.is_file() else db)
    print(f"Mode: {'EXECUTE' if args.execute else 'DRY-RUN'}")
    print(f"Preserved: {', '.join(sorted(PRESERVE_TABLES))}")
    for tbl, where, n in plans:
        print(f"  {tbl}: would delete {n:,} rows where {where}")
    print(f"Total rows targeted: {total:,}")
    if args.execute:
        t0 = time.monotonic()
        execute_prune(db, plans)
        print(f"Done in {time.monotonic() - t0:.2f}s — consider VACUUM offline if size still large.")
    else:
        print("No changes made. Re-run with --execute to delete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())