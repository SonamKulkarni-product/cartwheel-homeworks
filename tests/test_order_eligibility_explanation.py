"""Authorized, read-only order explanations use the course reference date."""

import pytest

from agent import db
from agent.agent import get_order_logic
from agent.auth import AuthContext

SHOPPER = AuthContext(1, "shopper")


@pytest.mark.parametrize("order_id,days,eligible,reason", [
    (3980, 45, False, "return_window_expired"),
    (4127, 12, True, "eligible"),
])
def test_demo_order_explanation(world, order_id, days, eligible, reason):
    result = get_order_logic(SHOPPER, order_id)
    explanation = result["order"]["refund_eligibility"]
    assert explanation["as_of"] == "2026-07-01"
    assert explanation["days_since_delivery"] == days
    assert explanation["return_window_days"] == 30
    assert explanation["eligible"] is eligible
    assert explanation["reason_code"] == reason
    assert explanation["policy_ids"] == ["cw-returns"]
    assert explanation["consistent_with_stored"] is True
    assert explanation["requires_human_review"] is False


@pytest.mark.parametrize("store_id,days,window,eligible,policy", [
    (2, 20, 14, False, "store-juniper-home-goods-policy"),
    (2, 14, 14, True, "store-juniper-home-goods-policy"),
    (7, 40, 45, True, "store-northwind-books-policy"),
])
def test_store_overrides(world_copy, store_id, days, window, eligible, policy):
    from datetime import date, timedelta
    delivery = (date(2026, 7, 1) - timedelta(days=days)).isoformat()
    with db.connection() as conn:
        conn.execute(
            "UPDATE orders SET store_id=?, delivered_at=?, refund_eligible=? WHERE id=4127",
            (store_id, delivery, int(eligible)),
        )
        conn.commit()
    explanation = get_order_logic(SHOPPER, 4127)["order"]["refund_eligibility"]
    assert explanation["return_window_days"] == window
    assert explanation["eligible"] is eligible
    assert explanation["policy_ids"] == ["cw-returns", "cw-store-overrides", policy]


def test_conflict_is_flagged_without_mutation(world_copy):
    with db.connection() as conn:
        conn.execute("UPDATE orders SET refund_eligible=1 WHERE id=3980")
        conn.commit()
        before = list(conn.iterdump())
    order = get_order_logic(SHOPPER, 3980)["order"]
    explanation = order["refund_eligibility"]
    assert order["refund_eligible"] is True
    assert explanation["eligible"] is False
    assert explanation["stored_eligible"] is True
    assert explanation["consistent_with_stored"] is False
    assert explanation["requires_human_review"] is True
    assert "human review" in explanation["warning"]
    with db.connection() as conn:
        assert list(conn.iterdump()) == before


@pytest.mark.parametrize("ctx", [AuthContext(2, "shopper"), AuthContext(9002, "merchant", 2)])
def test_denied_before_explanation(world, monkeypatch, ctx):
    def forbidden(*args):
        raise AssertionError("Must authorize before reading eligibility context")
    monkeypatch.setattr(db, "world_asof", forbidden)
    monkeypatch.setattr(db, "get_store", forbidden)
    result = get_order_logic(ctx, 3980)
    assert result["error"] == "permission_denied"
    assert "order" not in result


def test_missing_store_does_not_invent_default_window(world, monkeypatch):
    monkeypatch.setattr(db, "get_store", lambda *args: None)
    explanation = get_order_logic(SHOPPER, 3980)["order"]["refund_eligibility"]
    assert explanation["eligible"] is None
    assert explanation["reason_code"] == "missing_store"
    assert explanation["return_window_days"] is None
    assert explanation["consistent_with_stored"] is None
    assert explanation["requires_human_review"] is True


def test_unknown_order_does_not_calculate(world, monkeypatch):
    def forbidden(*args):
        raise AssertionError("No calculation for an unknown order")
    monkeypatch.setattr(db, "world_asof", forbidden)
    assert get_order_logic(SHOPPER, 99999999)["error"] == "not_found"
