"""Offline HW2 tracing checks; no model, Docker, or Langfuse required."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent.auth import AuthContext
from observability import instrument
from observability.instrument import _set_permission_denied_attributes, record_tool_result


@pytest.mark.parametrize("result,expected", [
    (
        {"ok": False, "error": "permission_denied", "reason": "Different store"},
        {"cartwheel.permission_denied": True,
         "cartwheel.permission_denied.reason": "Different store"},
    ),
    (
        {"ok": False, "error": "permission_denied"},
        {"cartwheel.permission_denied": True, "cartwheel.permission_denied.reason": ""},
    ),
    ({"ok": True}, {"cartwheel.permission_denied": False}),
    (
        {"ok": False, "error": "not_eligible", "reason": "Return window expired"},
        {"cartwheel.permission_denied": False},
    ),
    ({}, {"cartwheel.permission_denied": False}),
])
def test_permission_attributes_on_recorded_span(result, expected):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        tracer = provider.get_tracer("hw2-offline-test")
        with tracer.start_as_current_span("test-tool") as span:
            _set_permission_denied_attributes(span, result)

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert dict(spans[0].attributes) == expected
        assert type(spans[0].attributes["cartwheel.permission_denied"]) is bool
    finally:
        provider.shutdown()


@pytest.mark.parametrize("ctx,result,expected", [
    (
        AuthContext(1, "shopper"), {"ok": True},
        {"cartwheel.user_role": "shopper", "cartwheel.user_id": "1",
         "cartwheel.permission_denied": False},
    ),
    (
        AuthContext(9002, "merchant", 2),
        {"ok": False, "error": "permission_denied", "reason": "Different store"},
        {"cartwheel.user_role": "merchant", "cartwheel.user_id": "9002",
         "cartwheel.store_id": "2", "cartwheel.permission_denied": True,
         "cartwheel.permission_denied.reason": "Different store"},
    ),
    (
        AuthContext(9501, "support"), {"ok": True},
        {"cartwheel.user_role": "support", "cartwheel.user_id": "9501",
         "cartwheel.permission_denied": False},
    ),
])
def test_identity_and_permission_on_same_tool_span(ctx, result, expected):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        tracer = provider.get_tracer("hw2-identity-test")
        with tracer.start_as_current_span("get_order.tool") as span:
            span.set_attribute("gen_ai.operation.name", "execute_tool")
            span.set_attribute("gen_ai.tool.name", "get_order")
            record_tool_result(ctx, result)

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert dict(spans[0].attributes) == {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "get_order",
            **expected,
        }
    finally:
        provider.shutdown()


def test_recorder_does_nothing_when_span_is_not_recording(monkeypatch):
    from opentelemetry.trace import INVALID_SPAN

    def unexpected_permission_recording(*args):
        raise AssertionError("Permission helper must not run when tracing is off")

    monkeypatch.setattr(instrument.trace, "get_current_span", lambda: INVALID_SPAN)
    monkeypatch.setattr(instrument, "_set_permission_denied_attributes", unexpected_permission_recording)
    record_tool_result(AuthContext(1, "shopper"), {"ok": True})


@pytest.mark.parametrize("request_body,expected_status", [
    ({"user_id": 1, "role": "admin"}, 400),
    ({"user_id": 99999999, "role": "shopper"}, 404),
    ({"user_id": 1, "role": "support"}, 403),
])
def test_session_creation_rejects_invalid_identity(
    world, tmp_path, monkeypatch, request_body, expected_status
):
    from fastapi.testclient import TestClient
    from server import app as server_app

    sessions = {}
    session_database = tmp_path / "sessions.db"
    monkeypatch.setattr(server_app, "_SESSIONS", sessions)
    monkeypatch.setattr(server_app, "SESSIONS_DB", session_database)

    def must_not_create_session_or_token(*args, **kwargs):
        raise AssertionError("Rejected identities must not receive sessions or tokens")

    monkeypatch.setattr(server_app, "SQLiteSession", must_not_create_session_or_token)
    monkeypatch.setattr(server_app, "create_token", must_not_create_session_or_token)
    # Without a context manager, TestClient does not run the server lifespan
    # or initialize Langfuse. Requests still exercise the real HTTP route.
    client = TestClient(server_app.app)
    try:
        response = client.post("/sessions", json=request_body)
    finally:
        client.close()

    assert response.status_code == expected_status
    assert "detail" in response.json()
    assert "token" not in response.json()
    assert sessions == {}
    assert not session_database.exists()
