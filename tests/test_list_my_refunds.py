"""Offline checks for the shopper refund list; use disposable data only."""
import asyncio
import sqlite3
import pytest
from agents.tool_context import ToolContext
from agent import db
from agent.auth import AuthContext
from agent.tools import list_my_refunds
from agent.agent import TOOLS_BY_ROLE, list_my_refunds as sdk_tool

SHOPPER = AuthContext(1, "shopper")

@pytest.fixture
def refund_world(world_copy):
    with db.connection() as conn:
        conn.execute("DELETE FROM refunds")
        conn.commit()
    return world_copy

def add_refund(order_id=4455, status="queued_for_approval", date="2026-07-01"):
    with db.connection() as conn:
        return db.insert_refund(conn, order_id=order_id, amount_cents=24000,
            reason="fixture", status=status, created_at=date)

def test_empty(refund_world):
    assert list_my_refunds(SHOPPER) == dict(ok=True, refunds=[], count=0,
        total_count=0, has_more=False, bank_settlement_status="unknown")

@pytest.mark.parametrize("status", ["auto_approved", "queued_for_approval"])
def test_one_refund_facts(refund_world, status):
    rid = add_refund(status=status)
    result = list_my_refunds(SHOPPER)
    assert result["refunds"] == [dict(refund_id=rid, order_id=4455,
        product_name="Heavy-Duty Vase", amount_usd=240.0, status=status,
        created_at="2026-07-01")]
    assert (result["count"], result["total_count"], result["has_more"]) == (1, 1, False)
    assert result["bank_settlement_status"] == "unknown"

def test_other_shopper_excluded(refund_world):
    own = add_refund()
    with db.connection() as conn:
        other = conn.execute("SELECT id FROM orders WHERE user_id=2 LIMIT 1").fetchone()[0]
    add_refund(order_id=other, date="2099-01-01")
    result = list_my_refunds(SHOPPER)
    assert [r["refund_id"] for r in result["refunds"]] == [own]
    assert result["total_count"] == 1
    result = list_my_refunds(AuthContext(2, "shopper"))
    assert result["count"] == 1
    assert result["refunds"][0]["order_id"] == other

@pytest.mark.parametrize("number", [2, 10, 12])
def test_limit_counts_ordering(refund_world, number):
    older = add_refund(date="2026-06-01")
    newer = [add_refund() for _ in range(number - 1)]
    result = list_my_refunds(SHOPPER)
    assert [r["refund_id"] for r in result["refunds"]] == (list(reversed(newer)) + [older])[:10]
    assert result["count"] == min(number, 10)
    assert result["total_count"] == number
    assert result["has_more"] == (number > 10)

@pytest.mark.parametrize("ctx", [AuthContext(9002, "merchant", 2), AuthContext(9501, "support")])
def test_denied_before_database(monkeypatch, ctx):
    def forbidden():
        raise AssertionError("Must reject before database access")
    monkeypatch.setattr(db, "connection", forbidden)
    assert list_my_refunds(ctx)["error"] == "permission_denied"

def test_read_only(refund_world):
    add_refund()
    def dump():
        with sqlite3.connect(refund_world) as conn:
            return "\n".join(conn.iterdump())
    before = dump()
    list_my_refunds(SHOPPER)
    assert dump() == before

def test_sdk_registration_and_context(refund_world):
    assert sdk_tool.params_json_schema["properties"] == {}
    assert "list_my_refunds" in [t.name for t in TOOLS_BY_ROLE["shopper"]]
    for role in ("merchant", "support"):
        assert "list_my_refunds" not in [t.name for t in TOOLS_BY_ROLE[role]]
    add_refund()
    context = ToolContext(context=SHOPPER, tool_name="list_my_refunds",
        tool_call_id="offline-test", tool_arguments="{}")
    result = asyncio.run(sdk_tool.on_invoke_tool(context, "{}"))
    assert result == list_my_refunds(SHOPPER)
