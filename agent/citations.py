"""Report citation problems for two narrowly defined policy claims.

This is an offline-capable checker, not a runtime guard or a general policy
fact-checker. An empty report means only that no violations were found for
the configured refund timeframe and escalation SLA wording. It does not
validate other policy claims, guarantee entailment, or change any response.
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
    lower = _number(facts["refund_processing_days_min"])
    upper = _number(facts["refund_processing_days_max"])
    sla = facts["support_escalation_sla_hours"]
    patterns = [
        ("refund_processing_time", "cw-refunds", re.compile(
            rf"\b{lower}(?:\s*(?:[-–—]|to)\s*|\s*-to-\s*){upper}"
            r"[ -]*business[ -]*days?\b", re.IGNORECASE)),
        ("escalation_sla", "cw-escalations", re.compile(
            rf"\b(?:within|in|up to)\s+{_number(sla)}[ -]*hours?\b", re.IGNORECASE)),
    ]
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
        })
    return violations
