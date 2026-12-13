"""Application adapters share the safe event schema without owning a tracer."""

import json
import logging
from unittest.mock import AsyncMock, Mock

import pytest
from agents import Agent
from agents.testing import ScriptedModel
from opentelemetry import trace

from tests.test_native_history import OWNER
from turnspan import Server
from turnspan.models import Page
from turnspan.observability import TurnspanJSONFormatter, record_span_event
from turnspan.operations import ListThreads
from turnspan.sqlite import SQLiteThreadStore


def test_unrelated_records_cannot_forward_messages_or_arbitrary_extras():
    record = logging.makeLogRecord({
        "msg": "private %s",
        "args": ("secret",),
        "exc_text": "private traceback",
        "stack_info": "private stack",
    })
    formatter = TurnspanJSONFormatter()
    assert formatter.format(record) == "{}"
    fake_event = Mock()
    vars(record)["turnspan_event"] = fake_event
    assert formatter.format(record) == "{}"
    fake_event.to_dict.assert_not_called()


@pytest.mark.parametrize("recording", [True, False])
async def test_request_events_in_json_and_current_span(
    tmp_path, monkeypatch, caplog, recording
):
    store = SQLiteThreadStore(tmp_path / "store.db")
    timeout = TimeoutError("private store detail")
    monkeypatch.setattr(store, "load_threads", AsyncMock(side_effect=timeout))
    server = Server(
        Agent(name="Test", model=ScriptedModel([])),
        store=store,
        on_diagnostic=record_span_event,
        on_request_finished=record_span_event,
    )
    span = Mock(spec=trace.Span)
    span.is_recording.return_value = recording
    with trace.use_span(span), caplog.at_level(logging.INFO, logger="turnspan"):
        with pytest.raises(TimeoutError) as caught:
            await server.execute(ListThreads(after="private cursor"), OWNER)
        assert caught.value is timeout

    formatter = TurnspanJSONFormatter()
    events = []
    for record in caplog.records:
        if hasattr(record, "turnspan_event"):
            extra = logging.makeLogRecord({
                **vars(record),
                "msg": "private message",
                "exc_text": "private traceback",
            })
            payload = formatter.format(extra)
            assert "private" not in payload
            events.append(json.loads(payload))
    failure, outcome = events
    assert failure["event"] == "operation.failed"
    assert outcome["event"] == "request.finished"
    assert failure["request_id"] == outcome["request_id"]
    assert failure["failure_id"] == outcome["failure_id"]
    assert failure["exception_type"] == "TimeoutError"
    assert failure["retry_safe"] is False
    span.record_exception.assert_not_called()
    span.set_status.assert_not_called()
    span.end.assert_not_called()
    if not recording:
        span.add_event.assert_not_called()
        return
    for call, event in zip(span.add_event.call_args_list, events, strict=True):
        assert call.args == (f"turnspan.{event['event']}",)
        assert call.kwargs["attributes"] == {
            f"turnspan.{key}": value
            for key, value in event.items()
            if key != "event" and value is not None
        }


async def test_broken_span_cannot_replace_a_successful_reply(tmp_path, caplog):
    server = Server(
        Agent(name="Test", model=ScriptedModel([])),
        store=SQLiteThreadStore(tmp_path / "store.db"),
        on_request_finished=record_span_event,
    )
    span = Mock(spec=trace.Span)
    span.is_recording.return_value = True
    span.add_event.side_effect = RuntimeError("private tracing failure")
    with trace.use_span(span):
        result = await server.execute(ListThreads(), OWNER)
    assert isinstance(result, Page) and not result.data
    span.add_event.assert_called_once()
    assert "private" not in caplog.text
