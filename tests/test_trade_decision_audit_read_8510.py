"""trade_decision_audit indexed read + error surfacing."""
from __future__ import annotations

import sqlite3

from analyst.trade_decision_audit_8510 import (
    ensure_trade_decision_audit,
    read_trade_decisions_with_status,
    record_trade_decision,
)


def test_ensure_creates_day_and_lane_indexes(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        ensure_trade_decision_audit(conn)
        conn.commit()
        names = {
            str(r[0]).lower()
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='trade_decision_audit'"
            )
        }
    assert "ix_trade_decision_audit_day_id" in names
    assert "ix_trade_decision_audit_lane_day_id" in names


def test_read_with_status_returns_rows(tmp_path):
    db = tmp_path / "ledger.sqlite3"

    class _B:
        ledger_db = db

    record_trade_decision(_B(), event_type="T", reason_code="X", detail="d", lane="prototype")
    rows, err = read_trade_decisions_with_status(db, limit=5)
    assert err is None
    assert len(rows) == 1