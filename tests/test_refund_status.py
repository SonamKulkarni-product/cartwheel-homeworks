"""Offline checks for the student-added refund status tool."""
import pytest
from agent import db
from agent.auth import AuthContext
from agent.agent import TOOLS_BY_ROLE, issue_refund_logic
from agent.tools import get_refund_status

SHOPPER = AuthContext(1, "shopper")
SUPPORT = AuthContext(9501, "support")


def test_no_refund_and_unknown_order(world_copy):
    assert get_refund_status(SHOPPER, 4127) == {
        "ok": True, "order_id": 4127, "refunds": [], "count": 0,
        "bank_settlement_status": "unknown"}
    assert get_refund_status(SUPPORT, 99999999)["error"] == "not_found"


@pytest.mark.parametrize("ctx", [AuthContext(2, "shopper"), AuthContext(9002, "merchant", 2)])
def test_denied_before_refund_query(world_copy, monkeypatch, ctx):
    def forbidden(*args):
        raise AssertionError("Refund lookup must not run before authorization")
    monkeypatch.setattr(db, "list_refunds_for_order", forbidden)
    assert get_refund_status(ctx, 4127)["error"] == "permission_denied"


@pytest.mark.parametrize("order_id,amount,status", [
    (4127, 84, "auto_approved"), (4455, 240, "queued_for_approval")])
def test_records_real_refund_status_without_writes(world_copy, order_id, amount, status):
    created = issue_refund_logic(SHOPPER, order_id, amount, "test")
    for ctx in [SHOPPER, AuthContext(9001, "merchant", 1), SUPPORT]:
        result = get_refund_status(ctx, order_id)
        assert result["count"] == 1
        refund = result["refunds"][0]
        assert refund["refund_id"] == created["refund_id"]
        assert refund["amount_usd"] == amount
        assert refund["status"] == status
        assert result["bank_settlement_status"] == "unknown"
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM refunds WHERE order_id=?", (order_id,)).fetchone()[0] == 1
        assert db.get_order(conn, order_id).status == ("refunded" if status == "auto_approved" else "delivered")


def test_multiple_refunds_newest_first(world_copy):
    with db.connection() as conn:
        first = db.insert_refund(conn, order_id=4127, amount_cents=1000,
            reason="first", status="auto_approved", created_at="2026-07-01")
        second = db.insert_refund(conn, order_id=4127, amount_cents=2000,
            reason="second", status="queued_for_approval", created_at="2026-07-02")
    result = get_refund_status(SHOPPER, 4127)
    assert [r["refund_id"] for r in result["refunds"]] == [second, first]


def test_registered_for_each_role():
    for tools in TOOLS_BY_ROLE.values():
        assert "get_refund_status" in [t.name for t in tools]
