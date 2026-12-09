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


def test_token_for_one_session_cannot_authorize_another(world, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from server import app as server_app

    monkeypatch.setattr(server_app, "_SESSIONS", {})
    monkeypatch.setattr(server_app, "SESSIONS_DB", tmp_path / "sessions.db")
    # Even the same authenticated user cannot swap tokens across sessions.
    first = server_app.create_session(server_app.SessionCreate(user_id=1, role="shopper"))
    second = server_app.create_session(server_app.SessionCreate(user_id=1, role="shopper"))
    assert first["session_id"] != second["session_id"]
    assert server_app.verify_token(first["token"])["session_id"] == first["session_id"]

    def must_not_build_agent(*args, **kwargs):
        raise AssertionError("Authorization must precede agent construction")

    async def must_not_run_agent(*args, **kwargs):
        raise AssertionError("A cross-session token must never execute the agent")

    monkeypatch.setattr(server_app, "build_agent", must_not_build_agent)
    monkeypatch.setattr(server_app.Runner, "run", must_not_run_agent)
    client = TestClient(server_app.app)
    try:
        response = client.post(
            f"/sessions/{second['session_id']}/messages",
            headers={"Authorization": f"Bearer {first['token']}"},
            json={"message": "Show my recent orders."},
        )
    finally:
        client.close()

    assert response.status_code == 403
    assert response.json() == {"detail": "token is for another session"}
    assert len(server_app._SESSIONS) == 2


def test_message_returns_reply_and_records_root_span(world, tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from opentelemetry import trace
    from server import app as server_app

    monkeypatch.setattr(server_app, "_SESSIONS", {})
    monkeypatch.setattr(server_app, "SESSIONS_DB", tmp_path / "sessions.db")
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "true")
    created = server_app.create_session(server_app.SessionCreate(user_id=1, role="shopper"))
    session_id = created["session_id"]
    stored_ctx, stored_session = server_app._SESSIONS[session_id]
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(server_app, "_tracer", provider.get_tracer("hw2-message-test"))
    agent = object()
    executions = []

    def fake_build_agent(ctx, model=None):
        assert ctx is stored_ctx
        assert model == "gpt-4o-mini"
        return agent

    async def fake_run(actual_agent, message, *, session, context, max_turns):
        assert actual_agent is agent
        assert session is stored_session
        assert context is stored_ctx
        assert max_turns == server_app.MAX_TURNS
        current = trace.get_current_span()
        assert current.is_recording()
        executions.append((message, current.get_span_context().span_id))
        return SimpleNamespace(final_output="Your order was delivered.")

    monkeypatch.setattr(server_app, "build_agent", fake_build_agent)
    monkeypatch.setattr(server_app.Runner, "run", fake_run)
    client = TestClient(server_app.app)
    try:
        response = client.post(
            f"/sessions/{session_id}/messages",
            headers={"Authorization": f"Bearer {created['token']}"},
            json={"message": "Where is order 4127?", "model": "gpt-4o-mini",
                  "scenario_id": "offline-order-lookup"},
        )
        assert response.status_code == 200
        version = server_app.prompt_version()
        assert response.json() == {
            "session_id": session_id, "reply": "Your order was delivered.",
            "prompt_version": version,
        }
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        root = spans[0]
        assert root.name == "cartwheel.session_message"
        assert root.parent is None
        assert executions == [("Where is order 4127?", root.context.span_id)]
        attributes = dict(root.attributes)
        assert attributes["cartwheel.session_id"] == session_id
        assert attributes["cartwheel.user_role"] == "shopper"
        assert attributes["cartwheel.user_id"] == "1"
        assert attributes["cartwheel.prompt_version"] == version
        assert attributes["cartwheel.scenario_id"] == "offline-order-lookup"
        assert json.loads(attributes["gen_ai.input.messages"]) == [
            {"role": "user", "parts": [{"type": "text", "content": "Where is order 4127?"}]}
        ]
        assert json.loads(attributes["gen_ai.output.messages"]) == [
            {"role": "assistant", "parts": [{"type": "text", "content": "Your order was delivered."}]}
        ]
    finally:
        client.close()
        provider.shutdown()
def test_content_capture_off_omits_message_text_but_preserves_metadata(world, tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from server import app as server_app

    monkeypatch.setattr(server_app, "_SESSIONS", {})
    monkeypatch.setattr(server_app, "SESSIONS_DB", tmp_path / "sessions.db")
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "false")
    created = server_app.create_session(server_app.SessionCreate(user_id=1, role="shopper"))
    session_id = created["session_id"]
    stored_ctx, stored_session = server_app._SESSIONS[session_id]
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(server_app, "_tracer", provider.get_tracer("hw2-content-off-test"))
    agent = object()
    message = "Private request: where is order 4127?"
    reply = "Private reply: your order was delivered."
    executions = []

    def fake_build_agent(ctx, model=None):
        assert ctx is stored_ctx
        return agent

    async def fake_run(actual_agent, actual_message, *, session, context, max_turns):
        assert actual_agent is agent
        assert session is stored_session
        assert context is stored_ctx
        executions.append(actual_message)
        return SimpleNamespace(final_output=reply)

    monkeypatch.setattr(server_app, "build_agent", fake_build_agent)
    monkeypatch.setattr(server_app.Runner, "run", fake_run)
    client = TestClient(server_app.app)
    try:
        response = client.post(
            f"/sessions/{session_id}/messages",
            headers={"Authorization": f"Bearer {created['token']}"},
            json={"message": message},
        )
        version = server_app.prompt_version()
        assert response.status_code == 200
        assert response.json() == {
            "session_id": session_id, "reply": reply, "prompt_version": version,
        }
        assert executions == [message]
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        root = spans[0]
        assert root.name == "cartwheel.session_message"
        assert root.parent is None
        attributes = dict(root.attributes)
        assert attributes["cartwheel.session_id"] == session_id
        assert attributes["cartwheel.user_role"] == "shopper"
        assert attributes["cartwheel.user_id"] == "1"
        assert attributes["cartwheel.prompt_version"] == version
        assert "gen_ai.input.messages" not in attributes
        assert "gen_ai.output.messages" not in attributes
        assert message not in json.dumps(attributes)
        assert reply not in json.dumps(attributes)
    finally:
        client.close()
        provider.shutdown()
