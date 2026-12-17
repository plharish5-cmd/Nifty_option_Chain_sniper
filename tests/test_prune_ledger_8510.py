"""prune_ledger_8510 dry-run must not delete."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_prune_dry_run_no_delete(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE strategy_decision_audit (id INTEGER PRIMARY KEY, session_day TEXT)"
        )
        conn.execute("INSERT INTO strategy_decision_audit(session_day) VALUES ('2020-01-01')")
        conn.commit()
    before = 1
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "prune_ledger_8510.py"), "--db", str(db)],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert proc.returncode == 0
    assert "DRY-RUN" in proc.stdout
    assert conn_total(db) == before


def conn_total(db: Path) -> int:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT COUNT(*) FROM strategy_decision_audit").fetchone()[0]