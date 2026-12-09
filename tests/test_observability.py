"""Offline HW2 tracing checks; no model, Docker, or Langfuse required."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from observability.instrument import _set_permission_denied_attributes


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
