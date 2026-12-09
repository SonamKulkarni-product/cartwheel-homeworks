"""Check and conservatively repair two narrowly defined policy citations.

This is an offline-capable checker, not a runtime guard or a general policy
fact-checker. An empty report means only that no violations were found for
the configured refund timeframe and escalation SLA wording. It does not
validate other policy claims or guarantee entailment. Repair is an explicit,
separate function; neither function is connected to the running agent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from agent.config import load_facts

_WORDS = {5: "five", 10: "ten", 24: r"twenty[ -]four"}
_POLICY_ID = re.compile(r"\[((?:cw-|store-)[a-z0-9-]+)\]")
_BOUNDARY = re.compile(r"[.!?;\n]")
_TRAILING_CITATIONS = re.compile(r"\s*(?:\[(?:cw-|store-)[a-z0-9-]+\]\s*)+")


def _number(value: int) -> str:
    alternatives = re.escape(str(value))
    if value in _WORDS:
        alternatives += "|" + _WORDS[value]
    return "(?:" + alternatives + ")"


def _evidence_supports(
    policy_id: str, pattern: re.Pattern[str], calls: Sequence[Mapping[str, Any]],
    *, expected_sla: int,
) -> bool:
    for call in calls:
        result = call.get("result")
        if not isinstance(result, Mapping) or result.get("ok") is not True:
            continue
        ids = result.get("policy_ids", [])
        if isinstance(ids, list) and policy_id in ids:
            if policy_id == "cw-refunds" and call.get("name") == "issue_refund":
                if pattern.search(str(result.get("note", ""))):
                    return True
            if policy_id == "cw-escalations" and call.get("name") == "escalate_to_human":
                if result.get("sla_hours") == expected_sla:
                    return True
        if call.get("name") == "get_policy" and result.get("policy_id") == policy_id:
            if pattern.search(str(result.get("body", ""))):
                return True
        if call.get("name") == "search_help_center":
            for document in result.get("results", []):
                if isinstance(document, Mapping) and document.get("policy_id") == policy_id:
                    if pattern.search(str(document.get("snippet", ""))):
                        return True
    return False


def _claim_patterns(facts: Mapping[str, Any]) -> list[tuple[str, str, re.Pattern[str]]]:
    lower = _number(facts["refund_processing_days_min"])
    upper = _number(facts["refund_processing_days_max"])
    sla = facts["support_escalation_sla_hours"]
    return [
        ("refund_processing_time", "cw-refunds", re.compile(
            rf"\b{lower}(?:\s*(?:[-–—]|to)\s*|\s*-to-\s*){upper}"
            r"[ -]*business[ -]*days?\b", re.IGNORECASE)),
        ("escalation_sla", "cw-escalations", re.compile(
            rf"\b(?:within|in|up to)\s+{_number(sla)}[ -]*hours?\b", re.IGNORECASE)),
    ]


def check_policy_citations(
    reply: str, tool_calls: Sequence[Mapping[str, Any]],
    *, facts: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Check citations after recognized claims against this run's tool results.

    Recognizes configured numeric/spelled-out refund day ranges and explicit
    ``within/in/up to N hours`` SLA phrases. Each citation must follow its
    duration in the same sentence/clause, or immediately after its terminal
    punctuation. A citation attached to a different detected claim does not
    count. Only bracketed policy IDs are accepted, matching the prompt format.

    Callers pass decoded {name, result} records from the current run. No model
    or tool is executed here. Invalid or failed evidence never supports a
    citation. Unknown wording and different numeric values are out of scope.
    """
    facts = load_facts() if facts is None else facts
    sla = facts["support_escalation_sla_hours"]
    patterns = _claim_patterns(facts)
    matches = sorted(
        [(match, kind, policy, pattern)
         for kind, policy, pattern in patterns for match in pattern.finditer(reply)],
        key=lambda item: item[0].start(),
    )
    violations = []
    for index, (match, kind, policy, pattern) in enumerate(matches):
        limit = matches[index + 1][0].start() if index + 1 < len(matches) else len(reply)
        boundary = _BOUNDARY.search(reply, match.end(), limit)
        if boundary:
            limit = boundary.start()
            # Accept the common "... business days. [cw-refunds]" form.
            trailing = _TRAILING_CITATIONS.match(reply, boundary.end())
            if trailing:
                limit = min(trailing.end(), matches[index + 1][0].start()
                            if index + 1 < len(matches) else len(reply))
        citations = _POLICY_ID.findall(reply[match.end():limit])
        supported = _evidence_supports(policy, pattern, tool_calls, expected_sla=sla)
        if policy not in citations:
            error = "incorrect_policy_citation" if citations else "missing_policy_citation"
        elif not supported:
            error = "unsupported_policy_citation"
        else:
            continue
        violations.append({
            "claim_type": kind,
            "claim": match.group(),
            "expected_policy_id": policy,
            "error": error,
            "evidence_available": supported,
            "claim_start": match.start(),
            "claim_end": match.end(),
        })
    return violations


def _conflicting_action_evidence(
    policy_id: str, calls: Sequence[Mapping[str, Any]], facts: Mapping[str, Any]
) -> bool:
    """Do not repair when successful action evidence is inconsistent.

    A missing or differently worded note is conservatively unverifiable,
    even if another tool result supports the recognized claim.
    """
    for call in calls:
        result = call.get("result")
        if not isinstance(result, Mapping) or result.get("ok") is not True:
            continue
        ids = result.get("policy_ids", [])
        if not isinstance(ids, list) or policy_id not in ids:
            continue
        if policy_id == "cw-escalations" and call.get("name") == "escalate_to_human":
            if result.get("sla_hours") != facts["support_escalation_sla_hours"]:
                return True
        if policy_id == "cw-refunds" and call.get("name") == "issue_refund":
            pattern = next(pattern for _, policy, pattern in _claim_patterns(facts)
                           if policy == policy_id)
            if not pattern.search(str(result.get("note", ""))):
                return True
    return False


def repair_policy_citations(
    reply: str, tool_calls: Sequence[Mapping[str, Any]],
    *, facts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert only missing, supported citations and retain an audit record.

    Never replace a wrong citation, invent evidence, change the model's
    wording, call a model/tool, or repeat a write action. Unverifiable or
    conflicting action evidence prevents repair for that policy. Original
    offsets refer to original_reply, so repeated identical claims are kept
    distinct. This remains limited to the checker's two known claim forms.
    """
    facts = load_facts() if facts is None else facts
    issues = check_policy_citations(reply, tool_calls, facts=facts)
    repairs = []
    blocked_policies = set()
    for issue in issues:
        policy = issue["expected_policy_id"]
        if issue["error"] != "missing_policy_citation" or not issue["evidence_available"]:
            continue
        if _conflicting_action_evidence(policy, tool_calls, facts):
            blocked_policies.add(policy)
            continue
        repairs.append({
            "claim_type": issue["claim_type"],
            "claim": issue["claim"],
            "policy_id": policy,
            "insert_at": issue["claim_end"],
            "inserted_text": f" [{policy}]",
        })
    repaired = reply
    for repair in reversed(repairs):
        offset = repair["insert_at"]
        repaired = repaired[:offset] + repair["inserted_text"] + repaired[offset:]
    remaining = check_policy_citations(repaired, tool_calls, facts=facts)
    for issue in remaining:
        if issue["expected_policy_id"] in blocked_policies:
            issue["repair_blocked_reason"] = "unverifiable_or_conflicting_action_evidence"
    return {
        "original_reply": reply,
        "reply": repaired,
        "repairs": repairs,
        "violations": remaining,
    }
