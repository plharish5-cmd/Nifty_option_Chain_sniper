"""strategy_decision_audit indexes + compact settings."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from analyst.audit_settings_compact_8510 import compact_selected_settings, expand_settings_in_audit_rows
from analyst.decision_audit_8510 import ensure_strategy_decision_audit, record


def test_strategy_audit_indexes_created(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        ensure_strategy_decision_audit(conn)
        names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='strategy_decision_audit'"
            )
        }
    assert "ix_strategy_decision_audit_day_id" in names
    assert "ix_strategy_decision_audit_lane_day_id" in names


def test_compact_settings_omits_repeat_full_json():
    class _B:
        pass

    backend = _B()
    settings = {"ema8_prototype": {"x": 1}, "directional_bias": "BOTH"}
    ctx = {}
    compact_selected_settings(backend, ctx, settings, stage="STATE")
    assert "selected_settings" in ctx
    assert ctx.get("selected_settings_hash")
    ctx2 = {}
    compact_selected_settings(backend, ctx2, settings, stage="STATE")
    assert "selected_settings" not in ctx2
    assert ctx2.get("selected_settings_hash") == ctx.get("selected_settings_hash")


def test_expand_settings_forward_fill():
    rows = expand_settings_in_audit_rows(
        [
            {"id": 1, "context": {"selected_settings": {"a": 1}, "selected_settings_hash": "h1"}},
            {"id": 2, "context": {"selected_settings_hash": "h1"}},
        ]
    )
    assert rows[1]["context"]["selected_settings"] == {"a": 1}


def test_expand_settings_id_desc_page_hash_first():
    """Newest row hash-only, older row in same LIMIT page has full JSON."""
    rows = expand_settings_in_audit_rows(
        [
            {"id": 100, "context": {"selected_settings_hash": "h1"}},
            {"id": 99, "context": {"selected_settings_hash": "h1"}},
            {"id": 50, "context": {"selected_settings": {"z": 9}, "selected_settings_hash": "h1"}},
        ]
    )
    assert rows[0]["context"]["selected_settings"] == {"z": 9}
    assert rows[1]["context"]["selected_settings"] == {"z": 9}


def test_connect_ledger_audit_failfast_timeout(tmp_path):
    from analyst.decision_audit_8510 import RULES
    from analyst.ledger_sqlite_8510 import AUDIT_FAILFAST_BUSY_TIMEOUT_MS, connect_ledger_audit_failfast

    assert float(RULES["db_timeout_seconds"]) == 0.02
    assert AUDIT_FAILFAST_BUSY_TIMEOUT_MS == 20
    db = tmp_path / "ledger.sqlite3"
    conn = connect_ledger_audit_failfast(str(db))
    ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    conn.close()
    assert int(ms) == AUDIT_FAILFAST_BUSY_TIMEOUT_MS


def test_record_appends_row(tmp_path):
    db = tmp_path / "ledger.sqlite3"

    class _B:
        ledger_db = db
        scanner_cfg = {}

    backend = _B()
    assert record(backend, {"strategy_id": "EMA8_PROTOTYPE", "direction": "LONG"}, "STATE", "x")
    with sqlite3.connect(db) as conn:
        n = conn.execute("SELECT COUNT(*) FROM strategy_decision_audit").fetchone()[0]
    assert n == 1