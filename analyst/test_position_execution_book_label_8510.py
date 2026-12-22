from analyst.position_execution_book_label_8510 import execution_book_label, enrich_position_execution_fields


def test_real_algo_requires_live_fill():
    assert execution_book_label({"mode": "BOTH", "live_filled": 0, "live_order_id": ""}) == "PAPER (LIVE REJECTED)"


def test_real_algo_with_order_id():
    assert execution_book_label({"mode": "BOTH", "live_filled": 0, "live_order_id": "OID123"}) == "REAL ALGO"


def test_enrich_price_type():
    row = enrich_position_execution_fields({"mode": "BOTH", "live_filled": 0})
    assert row["execution_book_label"] == "PAPER (LIVE REJECTED)"
    assert row["price_type"] == "PAPER_LIVE_REJECTED"