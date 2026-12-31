"""The same request, decision and final state must be visible across boundaries."""

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel, assistant_message
from starlette.requests import Request

from tests.helpers.server import DEFAULT_CONTEXT
from tests.helpers.turn_server import create_thread
from tests.test_fastapi import make_client
from tests.test_native_history import message
from turnspan import Server
from turnspan.diagnostics import (
    Delivery,
    Diagnostic,
    Operation,
    Outcome,
    RequestOutcome,
    Stage,
    current_request_id,
)
from turnspan.errors import (
    ConfigurationError,
    ConflictError,
    Recovery,
    TurnSupersededError,
)
from turnspan.fastapi import (
    ChatKitStreamingResponse,
    process_operation,
    process_request,
)
from turnspan.operations import CreateThread, ListThreads
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("fault", ["configuration", "start", "fallback"])
def test_every_system_reference_has_one_matching_decision(tmp_path, caplog, fault):
    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []

    class Store(SQLiteThreadStore):
        async def start_turn(self, *args, **kwargs):
            if fault == "fallback":
                raise TurnSupersededError("private")
            raise ConflictError("private")

        async def load_turn_state(self, *args, **kwargs):
            raise TimeoutError("private")

    async def prepare(thread, item, context):
        if fault == "configuration":
            raise ConfigurationError("private")
        return item

    server = Server(
        Agent(name="Synthetic", model=ScriptedModel([])),
        store=Store(tmp_path / "test.db"),
        prepare_user_message=prepare,
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    with make_client(server) as client:
        response = client.post("/chatkit", content=create_thread().model_dump_json())
    (report,) = reports
    (outcome,) = outcomes
    reference = response.headers["x-request-id"]
    assert report.request_id == outcome.request_id == reference
    assert reference in response.text and reference in caplog.text
    assert outcome.failure_id == report.failure_id and report.parent_failure_id is None
    assert report.operation is outcome.operation is Operation.THREAD_CREATE
    assert report.turn_id == outcome.turn_id
    assert outcome.http_status == response.status_code
    if fault == "configuration":
        assert report.stage is Stage.PREPARE_USER_MESSAGE
        assert report.recovery is Recovery.CONTACT_SUPPORT
        assert response.status_code == 500 and "Contact support" in response.text
        assert outcome.delivery is Delivery.PREPARED
    else:
        assert report.stage is (
            Stage.START_TURN if fault == "start" else Stage.RECONCILE_TURN
        )
        assert report.recovery is Recovery.VERIFY
        assert response.status_code == 200 and "Check any actions" in response.text
        assert outcome.delivery is Delivery.SENT
        assert outcome.outcome is Outcome.UNCONFIRMED
    assert not report.retry_safe
    assert "private" not in response.text + caplog.text + repr(reports) + repr(outcomes)
    assert set(report.to_dict()) == {
        "event",
        "schema_version",
        "operation",
        "stage",
        "code",
        "severity",
        "request_id",
        "failure_id",
        "parent_failure_id",
        "turn_id",
        "execution_id",
        "revision",
        "state",
        "exception_type",
        "elapsed_ms",
        "outcome",
        "recovery",
        "retry_safe",
    }
    for event in (report, outcome):
        assert json.loads(json.dumps(event.to_dict())) == event.to_dict()
        assert event.schema_version == 2


@pytest.mark.parametrize("catch_first", [False, True])
async def test_propagation_and_recovery_keep_distinct_identities(tmp_path, catch_first):
    class CallbackError(TimeoutError):
        @property
        def __dict__(self):  # pyright: ignore[reportIncompatibleVariableOverride]
            raise AssertionError("Reporting cannot rely on application properties")

    class Store(SQLiteThreadStore):
        async def load_threads(self, *args, **kwargs):
            error = CallbackError("private")
            error._turnspan_identity = []  # pyright: ignore[reportAttributeAccessIssue]
            raise error

        async def begin_turn(self, *args, **kwargs):
            raise TimeoutError("private second failure")

    async def prepare(thread, item, context):
        try:
            await server.execute(ListThreads(), context)
        except CallbackError:
            if not catch_first:
                raise
        return item

    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    server = Server(
        Agent(name="Synthetic"),
        store=Store(tmp_path / "test.db"),
        prepare_user_message=prepare,
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    with pytest.raises(TimeoutError):
        await server.execute(CreateThread(input=message("private")), DEFAULT_CONTEXT)
    (outcome,) = outcomes
    assert [d.stage for d in reports] == (
        [Stage.LOAD_THREADS, Stage.BEGIN_TURN] if catch_first else [Stage.LOAD_THREADS]
    )
    assert len({d.failure_id for d in reports}) == len(reports)
    assert all(
        d.request_id == outcome.request_id and d.parent_failure_id is None
        for d in reports
    )
    assert outcome.failure_id == reports[-1].failure_id
    assert current_request_id() is None


def test_http_ends_once_per_request_including_validation_and_visitor_errors(tmp_path):
    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    server = Server(
        Agent(name="Synthetic", model=ScriptedModel([[assistant_message("ok")]])),
        store=SQLiteThreadStore(tmp_path / "test.db"),
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    with make_client(server) as client:
        for body, status in (
            ("{", 400),
            ("{}", 422),
            ('{"type":"threads.get_by_id","params":{"thread_id":"missing"}}', 404),
            ('{"type":"threads.list","params":{}}', 200),
            (create_thread().model_dump_json(), 200),
        ):
            response = client.post("/chatkit", content=body)
            assert response.status_code == outcomes[-1].http_status == status
            assert response.headers["x-request-id"] == outcomes[-1].request_id
    assert not reports and len(outcomes) == 5
    assert len({o.request_id for o in outcomes}) == 5
    assert [o.outcome for o in outcomes] == [Outcome.REJECTED] * 3 + [
        Outcome.SUCCEEDED
    ] * 2
    assert outcomes[-1].state is TurnState.COMPLETED
    assert outcomes[-1].delivery is Delivery.SENT
    assert all(o.delivery is Delivery.PREPARED for o in outcomes[:-1])


@pytest.mark.parametrize("mode", ["drain", "close", "disconnect", "send_error"])
async def test_stream_finishes_once_after_the_last_delivery_step(tmp_path, mode):
    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    server = Server(
        Agent(name="Synthetic", model=ScriptedModel([[assistant_message("ok")]])),
        store=SQLiteThreadStore(tmp_path / "test.db"),
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    stream = await server.process(create_thread(), DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    assert not outcomes

    async def send(frame):
        if frame.get("body"):
            if mode == "send_error":
                raise RuntimeError("private send error")
            await asyncio.Event().wait()

    async def receive():
        if mode == "send_error":
            await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    if mode == "drain":

        async def consume():
            assert [e async for e in stream]

        await asyncio.create_task(consume())
    elif mode == "close":
        await stream.aclose()
    else:
        response = ChatKitStreamingResponse(stream)
        async with asyncio.timeout(5):
            try:
                await response(
                    {"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send
                )
            except RuntimeError as error:
                assert mode == "send_error" and str(error) == "private send error"
    await stream.aclose()
    (outcome,) = outcomes
    assert outcome.request_id == stream.request_id and outcome.turn_id == stream.turn_id
    assert outcome.state is stream.final_state
    assert (
        outcome.delivery
        is {
            "drain": Delivery.RETURNED,
            "close": Delivery.CANCELLED,
            "disconnect": Delivery.DISCONNECTED,
            "send_error": Delivery.FAILED,
        }[mode]
    )
    if mode == "send_error":
        (report,) = reports
        assert report.stage is Stage.CHATKIT_HTTP_SEND
        assert report.failure_id == outcome.failure_id
    else:
        assert not reports and outcome.failure_id is None


async def test_sink_faults_and_reused_errors_remain_request_local(
    tmp_path, monkeypatch, caplog
):
    original = TimeoutError("private")
    store = SQLiteThreadStore(tmp_path / "test.db")
    monkeypatch.setattr(store, "load_threads", AsyncMock(side_effect=original))
    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []

    def fail(event):
        outcomes.append(event)
        raise asyncio.CancelledError("private observer failure")

    server = Server(
        Agent(name="Synthetic"),
        store=store,
        on_diagnostic=reports.append,
        on_request_finished=fail,
    )
    with caplog.at_level(logging.INFO, "turnspan"):
        for _ in range(2):
            with pytest.raises(TimeoutError) as caught:
                await server.execute(ListThreads(), DEFAULT_CONTEXT)
            assert caught.value is original
    assert len({d.failure_id for d in reports}) == len(outcomes) == 2
    assert [o.failure_id for o in outcomes] == [r.failure_id for r in reports]
    assert "private" not in caplog.text


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
@pytest.mark.parametrize("blocked", ["headers", "event", "end", "transport_timeout"])
async def test_stalled_stream_send_fails_once_and_settles_turn(tmp_path, spec, blocked):
    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    store = SQLiteThreadStore(tmp_path / "delivery.db")
    server = Server(
        Agent(name="Synthetic", model=ScriptedModel([[assistant_message("ok")]])),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    operation = create_thread()
    scope = {"type": "http", "asgi": {"spec_version": spec}}
    listener_closed = asyncio.Event()
    stalled = asyncio.Event()
    frames = []
    transport_timeout = TimeoutError("private transport detail")

    async def receive():
        try:
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}
        finally:
            listener_closed.set()

    async def send(frame):
        part = (
            "headers"
            if frame["type"] == "http.response.start"
            else ("event" if frame["more_body"] else "end")
        )
        frames.append(part)
        if blocked == "transport_timeout" and part == "event":
            raise transport_timeout
        if part == blocked:
            await stalled.wait()

    if spec == "2.3":

        async def read():
            return {
                "type": "http.request",
                "body": operation.model_dump_json().encode(),
            }

        response = await process_request(
            server, Request(scope, read), DEFAULT_CONTEXT, send_timeout_seconds=0.05
        )
    else:
        response = await process_operation(
            server, operation, DEFAULT_CONTEXT, send_timeout_seconds=0.05
        )
    async with asyncio.timeout(5):
        with pytest.raises(TimeoutError) as caught:
            await response(scope, receive, send)
    assert listener_closed.is_set()
    assert frames[-1] == ("event" if blocked == "transport_timeout" else blocked)
    if blocked == "transport_timeout":
        assert caught.value is transport_timeout
    (report,) = reports
    (outcome,) = outcomes
    assert report.stage is Stage.CHATKIT_HTTP_SEND
    assert report.exception_type == "TimeoutError"
    assert report.failure_id == outcome.failure_id
    assert outcome.delivery is Delivery.FAILED
    assert outcome.http_status == (None if blocked == "headers" else 200)
    assert outcome.state is not None
    assert outcome.turn_id is not None
    reopened = SQLiteThreadStore(tmp_path / "delivery.db")
    (thread,) = (await reopened.load_threads(2, None, "asc", DEFAULT_CONTEXT)).data
    state = await reopened.load_turn_state(thread.id, outcome.turn_id, DEFAULT_CONTEXT)
    assert state is outcome.state
    if blocked == "end":
        assert outcome.state is TurnState.COMPLETED
        assert outcome.outcome is Outcome.SUCCEEDED
        items = await reopened.load_thread_items(
            thread.id, None, 10, "asc", DEFAULT_CONTEXT, include_hidden=False
        )
        assert items.data[-1].type == "assistant_message"
    elif blocked == "headers":
        assert outcome.state is TurnState.ABANDONED
        assert outcome.outcome is Outcome.FAILED
    else:
        assert outcome.state is TurnState.CANCELLED
        assert outcome.outcome is Outcome.CANCELLED


async def test_late_disconnect_does_not_reclassify_a_saved_reply(tmp_path):
    from starlette.requests import ClientDisconnect

    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    server = Server(
        Agent(name="Synthetic", model=ScriptedModel([[assistant_message("ok")]])),
        store=SQLiteThreadStore(tmp_path / "final.db"),
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    stream = await server.process(create_thread(), DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)

    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(frame):
        if frame["type"] == "http.response.body" and not frame.get("more_body"):
            raise BrokenPipeError("private")

    response = ChatKitStreamingResponse(stream)
    with pytest.raises(ClientDisconnect):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    (outcome,) = outcomes
    assert not reports
    assert outcome.state is TurnState.COMPLETED
    assert outcome.outcome is Outcome.SUCCEEDED
    assert outcome.delivery is Delivery.DISCONNECTED


async def test_failed_finish_hook_leaves_the_saved_reply_successful(tmp_path):
    async def finished(turn, outcome):
        raise RuntimeError("private hook failure")

    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    server = Server(
        Agent(name="Synthetic", model=ScriptedModel([[assistant_message("ok")]])),
        store=SQLiteThreadStore(tmp_path / "hook.db"),
        run_config=RunConfig(tracing_disabled=True),
        on_turn_finished=finished,
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    stream = await server.process(create_thread(), DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    assert [event async for event in stream]
    (report,) = reports
    (outcome,) = outcomes
    assert report.request_id == outcome.request_id
    assert report.recovery is Recovery.REPAIR_OBSERVER
    assert outcome.outcome is Outcome.SUCCEEDED and outcome.failure_id is None
    assert outcome.state is TurnState.COMPLETED
