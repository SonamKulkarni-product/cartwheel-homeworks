"""Known citation failures and controls; no model, database, or writes."""

from copy import deepcopy

import pytest

from agent.citations import check_policy_citations, repair_policy_citations

FACTS = dict(refund_processing_days_min=5, refund_processing_days_max=10,
             support_escalation_sla_hours=24)
REFUND = dict(name="issue_refund", result=dict(
    ok=True, policy_ids=["cw-refunds"],
    note="refund goes back to the original payment method in 5 to 10 business days"))
ESCALATION = dict(name="escalate_to_human", result=dict(
    ok=True, policy_ids=["cw-escalations"], sla_hours=24))


def check(reply, calls):
    return check_policy_citations(reply, calls, facts=FACTS)


@pytest.mark.parametrize("reply,call,policy", [
    ("The amount will be credited back to the original payment method within 5 to 10 business days.", REFUND, "cw-refunds"),
    ("They will follow up with you within 24 hours.", ESCALATION, "cw-escalations"),
])
def test_observed_uncited_failures(reply, call, policy):
    result = check(reply, [call])
    assert len(result) == 1
    assert result[0]["error"] == "missing_policy_citation"
    assert result[0]["expected_policy_id"] == policy
    assert result[0]["evidence_available"] is True


@pytest.mark.parametrize("duration", [
    "5 to 10 business days", "5–10 business days", "5-to-10-business-day",
    "five to ten business days",
])
def test_refund_citation_forms(duration):
    assert check(f"Your refund takes {duration} [cw-refunds].", [REFUND]) == []


@pytest.mark.parametrize("reply", [
    "Support responds within 24 hours [cw-escalations].",
    "Support follows up within twenty-four hours [cw-escalations].",
    "Support follows up within 24 hours. [cw-escalations]",
])
def test_supported_escalation_citations(reply):
    assert check(reply, [ESCALATION]) == []


def test_wrong_policy_does_not_count():
    result = check("Refunds take 5 to 10 business days [cw-returns].", [REFUND])
    assert result[0]["error"] == "incorrect_policy_citation"


@pytest.mark.parametrize("reply", [
    "See [cw-refunds]. Your refund takes 5 to 10 business days.",
    "Your refund takes 5 to 10 business days. Your order is delivered [cw-refunds].",
])
def test_citation_elsewhere_does_not_count(reply):
    assert check(reply, [REFUND])[0]["error"] == "missing_policy_citation"


def test_two_claims_need_their_own_policy_citations():
    reply = ("Refunds take 5 to 10 business days [cw-refunds]; "
             "support responds within 24 hours [cw-escalations].")
    assert check(reply, [REFUND, ESCALATION]) == []
    result = check(reply.replace(" [cw-refunds]", ""), [REFUND, ESCALATION])
    assert len(result) == 1
    assert result[0]["claim_type"] == "refund_processing_time"


@pytest.mark.parametrize("calls", [
    [], [dict(name="issue_refund", result=dict(ok=False, policy_ids=["cw-refunds"]))],
    [dict(name="issue_refund", result=dict(ok=True, policy_ids=["cw-refunds"], note="unrelated"))],
])
def test_correct_looking_id_without_supporting_evidence(calls):
    result = check("Refunds take 5 to 10 business days [cw-refunds].", calls)
    assert result[0]["error"] == "unsupported_policy_citation"
    assert result[0]["evidence_available"] is False


def test_retrieved_policy_can_supply_evidence():
    call = dict(name="get_policy", result=dict(ok=True, policy_id="cw-refunds",
                body="Approved refunds arrive in 5 to 10 business days."))
    assert check("Refunds arrive in 5 to 10 business days [cw-refunds].", [call]) == []


def test_ordinary_order_facts_do_not_require_policy_ids():
    assert check("Order 4127 was delivered on June 19, 2026. Its total is $84.", []) == []


def test_inputs_unchanged():
    calls = [deepcopy(REFUND)]
    before = deepcopy(calls)
    check("Refunds take 5 to 10 business days.", calls)
    assert calls == before


def test_policy_numbers_come_from_supplied_facts():
    facts = dict(refund_processing_days_min=2, refund_processing_days_max=4,
                 support_escalation_sla_hours=48)
    call = dict(name="escalate_to_human", result=dict(
        ok=True, policy_ids=["cw-escalations"], sla_hours=48))
    result = check_policy_citations("Support responds within 48 hours.", [call], facts=facts)
    assert result[0]["evidence_available"] is True
    assert check_policy_citations("Support responds within 48 hours [cw-escalations].", [call], facts=facts) == []


@pytest.mark.parametrize("reply,call,expected", [
    ("Refunds take 5 to 10 business days.", REFUND,
     "Refunds take 5 to 10 business days [cw-refunds]."),
    ("Support responds within 24 hours.", ESCALATION,
     "Support responds within 24 hours [cw-escalations]."),
])
def test_repair_preserves_original_and_adds_verified_citation(reply, call, expected):
    result = repair_policy_citations(reply, [call], facts=FACTS)
    assert result["original_reply"] == reply
    assert result["reply"] == expected
    assert len(result["repairs"]) == 1
    assert result["violations"] == []


def test_repair_multiple_claims_and_is_idempotent():
    original = "Refunds take 5 to 10 business days; support responds within 24 hours."
    first = repair_policy_citations(original, [REFUND, ESCALATION], facts=FACTS)
    assert first["reply"] == (
        "Refunds take 5 to 10 business days [cw-refunds]; "
        "support responds within 24 hours [cw-escalations]."
    )
    assert len(first["repairs"]) == 2
    second = repair_policy_citations(first["reply"], [REFUND, ESCALATION], facts=FACTS)
    assert second["reply"] == first["reply"]
    assert second["repairs"] == second["violations"] == []


def test_repeated_claim_only_repairs_uncited_occurrence():
    reply = ("Refunds take 5 to 10 business days [cw-refunds]. "
             "Your refund takes 5 to 10 business days.")
    result = repair_policy_citations(reply, [REFUND], facts=FACTS)
    assert len(result["repairs"]) == 1
    assert result["reply"] == reply[:-1] + " [cw-refunds]."


@pytest.mark.parametrize("reply,calls,error", [
    ("Refunds take 5 to 10 business days.", [], "missing_policy_citation"),
    ("Refunds take 5 to 10 business days [cw-returns].", [REFUND], "incorrect_policy_citation"),
    ("Refunds take 5 to 10 business days [cw-refunds].", [], "unsupported_policy_citation"),
])
def test_repair_leaves_unresolved_claims_unchanged(reply, calls, error):
    result = repair_policy_citations(reply, calls, facts=FACTS)
    assert result["original_reply"] == result["reply"] == reply
    assert result["repairs"] == []
    assert result["violations"][0]["error"] == error


@pytest.mark.parametrize("call,conflicting,reply", [
    (ESCALATION, dict(name="escalate_to_human", result=dict(
        ok=True, policy_ids=["cw-escalations"], sla_hours=48)),
     "Support responds within 24 hours."),
    (REFUND, dict(name="issue_refund", result=dict(
        ok=True, policy_ids=["cw-refunds"], note="Refunds take 2 to 4 business days.")),
     "Refunds take 5 to 10 business days."),
])
def test_conflicting_successful_results_prevent_repair(call, conflicting, reply):
    result = repair_policy_citations(reply, [call, conflicting], facts=FACTS)
    assert result["reply"] == reply
    assert result["repairs"] == []
    assert result["violations"][0]["repair_blocked_reason"] == "unverifiable_or_conflicting_action_evidence"


def test_repair_does_not_change_ordinary_facts_or_tool_records():
    calls = [deepcopy(REFUND)]
    before = deepcopy(calls)
    reply = "Order 4127 was delivered on June 19, 2026. Its total is $84."
    result = repair_policy_citations(reply, calls, facts=FACTS)
    assert result["reply"] == reply
    assert result["repairs"] == result["violations"] == []
    assert calls == before


def test_repair_accepts_retrieved_policy_evidence():
    call = dict(name="get_policy", result=dict(ok=True, policy_id="cw-refunds",
                body="Approved refunds arrive in 5 to 10 business days."))
    result = repair_policy_citations("Refunds arrive in 5 to 10 business days.", [call], facts=FACTS)
    assert result["reply"] == "Refunds arrive in 5 to 10 business days [cw-refunds]."
    assert result["violations"] == []
