"""Offline examples for deterministic refund eligibility explanations."""

from datetime import date, timedelta

import pytest

from seed.eligibility import (
    effective_return_window_days,
    explain_refund_eligibility,
    is_refund_eligible,
)

AS_OF = date(2026, 7, 1)


@pytest.mark.parametrize(
    "status,days_ago,expected_eligible,expected_reason",
    [
        ("delivered", 0, True, "eligible"),
        ("delivered", 12, True, "eligible"),
        ("delivered", 30, True, "eligible"),
        ("delivered", 31, False, "return_window_expired"),
        ("delivered", 45, False, "return_window_expired"),
        ("delivered", -1, False, "delivery_in_future"),
        ("delivered", None, False, "missing_delivery_date"),
        ("placed", None, False, "status_not_delivered"),
        ("shipped", None, False, "status_not_delivered"),
        ("cancelled", 5, False, "status_not_delivered"),
        ("refunded", 5, False, "already_refunded"),
    ],
)
def test_explanation_facts_and_existing_boolean_contract(
    status, days_ago, expected_eligible, expected_reason
):
    delivered_at = AS_OF - timedelta(days=days_ago) if days_ago is not None else None
    arguments = dict(
        status=status, delivered_at=delivered_at, as_of=AS_OF, return_window_days=30
    )

    result = explain_refund_eligibility(**arguments)

    assert result == {
        "eligible": expected_eligible,
        "reason_code": expected_reason,
        "status": status,
        "delivered_at": delivered_at.isoformat() if delivered_at is not None else None,
        "as_of": "2026-07-01",
        "days_since_delivery": days_ago,
        "return_window_days": 30,
    }
    assert is_refund_eligible(**arguments) is expected_eligible


@pytest.mark.parametrize(
    "override,days_ago,expected_eligible",
    [(None, 20, True), (14, 14, True), (14, 15, False), (14, 20, False),
     (45, 40, True), (45, 45, True), (45, 46, False)],
)
def test_explanation_uses_effective_store_window(override, days_ago, expected_eligible):
    window = effective_return_window_days(30, override)
    result = explain_refund_eligibility(
        status="delivered", delivered_at=AS_OF - timedelta(days=days_ago),
        as_of=AS_OF, return_window_days=window,
    )
    assert result["return_window_days"] == (30 if override is None else override)
    assert result["eligible"] is expected_eligible
    assert result["reason_code"] == ("eligible" if expected_eligible else "return_window_expired")
