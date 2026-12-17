"""8600 SQLite execmany concurrency (ivtrack / chain_snap path)."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ict_smc_app" / "backend"))

from app import db  # noqa: E402


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.sqlite3")
    with db._lock:
        if db._conn is not None:
            db._conn.close()
            db._conn = None
    yield
    with db._lock:
        if db._conn is not None:
            db._conn.close()
            db._conn = None


def test_execmany_concurrent_no_transaction_error(isolated_db):
    rows_a = [("13", 1000 + i, 1.0, 2.0, 0.5, 1.5, 0.0) for i in range(50)]
    rows_b = [("13", 2000 + i, 1.0, 2.0, 0.5, 1.5, 0.0) for i in range(50)]
    err: list = []

    def _run(rows):
        try:
            db.execmany(
                "INSERT OR REPLACE INTO candles_1m (sec_id, ts, o, h, l, c, v) VALUES (?,?,?,?,?,?,?)",
                rows,
            )
        except Exception as exc:
            err.append(exc)

    threads = [
        threading.Thread(target=_run, args=(rows_a,)),
        threading.Thread(target=_run, args=(rows_b,)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not err, err
    n = db.query("SELECT COUNT(*) AS c FROM candles_1m")[0]["c"]
    assert n == 100