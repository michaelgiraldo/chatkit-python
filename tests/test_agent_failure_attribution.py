"""Keep SDK failures distinguishable without reporting tool inputs or responses."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from agents import (
    Agent,
    AgentHooks,
    GuardrailFunctionOutput,
    InputGuardrailTripwireTriggered,
    ModelBehaviorError,
    ModelRefusalError,
    ModelSettings,
    ModelTimeoutError,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
    RunResultStreaming,
    StreamEvent,
    function_tool,
    input_guardrail,
)
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from openai import CallFinishedEvent, RetryEvent

from tests.helpers.provider import mock_client, responses_stream
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan import Server
from turnspan.diagnostics import Diagnostic, Outcome, RequestOutcome, Stage
from turnspan.errors import FailureCode, Recovery
from turnspan.events import ErrorEvent
from turnspan.operations import CreateThread
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    "result", ["complete", "read_error", "rate_limited", "long_wait"]
)
async def test_provider_retry_and_stream_handoff_do_not_finish_the_turn(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    result: str,
):
    retries: list[RetryEvent] = []
    calls: list[CallFinishedEvent] = []
    outcomes: list[RequestOutcome] = []
    attempts = 0

    class Body(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            if result == "read_error":
                raise httpx2.ReadError("Synthetic stream interruption")
            yield responses_stream(1).encode()

    def respond(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1 or result == "rate_limited":
            return httpx2.Response(
                429,
                headers={"retry-after": "121"}
                if result == "long_wait"
                else {"retry-after-ms": "1"},
                json={"error": {"message": "Busy"}},
            )
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Body()
        )

    async with mock_client(respond).with_options(
        max_retries=1, on_retry=retries.append, on_call_finished=calls.append
    ) as client:
        server = Server(
            Agent(
                name="Example",
                model=OpenAIResponsesModel("synthetic", client),
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore(tmp_path / "retry.db"),
            delivery=delivery,
            on_request_finished=outcomes.append,
            run_config=RunConfig(tracing_disabled=True),
        )
        stream = await server.execute(CreateThread(input=message("Example")), OWNER)
        assert isinstance(stream, StreamingResult)
        completed = result == "complete"
        async with asyncio.timeout(5):
            events = await run(
                stream, TurnState.COMPLETED if completed else TurnState.FAILED
            )

    (call,) = calls
    (outcome,) = outcomes
    if result == "long_wait":
        assert not retries and call.stop_reason == "retry_delay_exceeded"
        assert attempts == call.attempts_sent == 1 and call.retries_sent == 0
    else:
        (retry,) = retries
        assert retry.call_id == call.call_id and retry.status_code == 429
        assert attempts == call.attempts_sent == 2 and call.retries_sent == 1
    # The client can report success before the first read fails.
    assert call.outcome == (
        "error" if result in {"rate_limited", "long_wait"} else "success"
    )
    assert outcome.outcome is (Outcome.SUCCEEDED if completed else Outcome.FAILED)
    assert outcome.state is stream.final_state
    if not completed:
        (error,) = [event for event in events if isinstance(event, ErrorEvent)]
        assert not error.allow_retry


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    ("fault", "stage", "code", "exception_type"),
    [
        ("model", Stage.AGENT_MODEL, FailureCode.MODEL, "ModelTimeoutError"),
        ("refusal", Stage.AGENT_MODEL, FailureCode.MODEL, "ModelRefusalError"),
        ("tool", Stage.AGENT_TOOL, FailureCode.TOOL, "ToolTimeoutError"),
        ("raw_timeout", Stage.AGENT_MODEL, FailureCode.MODEL, "TimeoutError"),
        ("hook", Stage.RUN_AGENT, FailureCode.AGENT, "TimeoutError"),
        ("hook_timeout", Stage.RUN_AGENT, FailureCode.AGENT, "ModelTimeoutError"),
        ("hook_refusal", Stage.RUN_AGENT, FailureCode.AGENT, "ModelRefusalError"),
        ("hook_behavior", Stage.RUN_AGENT, FailureCode.AGENT, "ModelBehaviorError"),
        ("cancelled", Stage.RUN_AGENT, FailureCode.AGENT, "CancelledError"),
    ],
)
async def test_classify_only_explicit_sdk_failures(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    fault: str,
    stage: Stage,
    code: FailureCode,
    exception_type: str,
    caplog: pytest.LogCaptureFixture,
):
    class FailingHook(AgentHooks):
        async def on_start(self, context, agent) -> None:
            if fault == "hook_timeout":
                raise ModelTimeoutError(1)
            if fault == "hook_refusal":
                raise ModelRefusalError("private refusal")
            if fault == "hook_behavior":
                raise ModelBehaviorError("private detail")
            raise TimeoutError("private callback timeout")

    @function_tool(timeout=0.01, timeout_behavior="raise_exception")
    async def private_operation() -> str:
        """Await the tool deadline."""
        return await asyncio.Future[str]()

    async def respond(_call):
        if fault == "raw_timeout":
            raise TimeoutError("private model timeout")
        if fault == "cancelled":
            raise asyncio.CancelledError("private cancellation")
        if fault == "refusal":
            raise ModelRefusalError("private refusal")
        await asyncio.Event().wait()
        raise AssertionError("Expected a model deadline")

    model = ScriptedModel(
        [[function_call("private_operation", {}, call_id="private_call")]]
        if fault == "tool"
        else [ModelStep(responder=respond)]
    )
    reports: list[Diagnostic] = []
    server = Server(
        Agent(
            name="Example",
            model=model,
            model_settings=ModelSettings(timeout=0.01 if fault == "model" else None),
            hooks=FailingHook() if fault.startswith("hook") else None,
            tools=[private_operation],
            output_guardrails=[allow_text],
        ),
        store=SQLiteThreadStore(tmp_path / "history.db"),
        delivery=delivery,
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("Example")), OWNER)
    assert isinstance(stream, StreamingResult)
    async with asyncio.timeout(5):
        events = await run(stream, TurnState.FAILED)
    (error,) = [event for event in events if isinstance(event, ErrorEvent)]
    (report,) = reports
    if fault.startswith("hook"):
        assert not model.calls
    assert report.stage is stage and report.code is code
    assert report.exception_type == exception_type
    assert report.recovery is Recovery.VERIFY and not error.allow_retry
    assert error.message and report.request_id == stream.request_id
    assert stream.request_id in error.message
    assert "private" not in repr(report) + repr(error) + caplog.text


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("fail_on_open", [False, True], ids=["read", "open"])
async def test_agent_cleanup_links_to_original_failure(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    fail_on_open: bool,
    monkeypatch: pytest.MonkeyPatch,
):
    class FailingEvents(AsyncIterator[StreamEvent]):
        async def __anext__(self) -> StreamEvent:
            raise ModelTimeoutError(1)

        async def aclose(self) -> None:
            raise OSError("private close failure")

    result = Mock(spec=RunResultStreaming)
    result.failure_stage = "output_guardrail" if fail_on_open else "model"
    result.is_complete = False
    expected = {Stage.CANCEL_AGENT_RUN}
    if fail_on_open:
        result.stream_events.side_effect = ModelTimeoutError(1)
    else:
        result.stream_events.return_value = FailingEvents()
        expected.add(Stage.CLOSE_AGENT_STREAM)
    result.cancel.side_effect = ValueError("private cancel failure")
    monkeypatch.setattr(Runner, "run_streamed", Mock(return_value=result))
    reports: list[Diagnostic] = []
    server = Server(
        Agent(name="Example", output_guardrails=[allow_text]),
        store=SQLiteThreadStore(tmp_path / "cleanup.db"),
        delivery=delivery,
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("Example")), OWNER)
    assert isinstance(stream, StreamingResult)
    events = await run(stream, TurnState.FAILED)
    assert sum(isinstance(event, ErrorEvent) for event in events) == 1
    result.cancel.assert_called_once_with()
    assert len(reports) == 1 + len(expected)
    (primary,) = [report for report in reports if report.parent_failure_id is None]
    assert primary.stage is Stage.AGENT_MODEL and primary.code is FailureCode.MODEL
    assert {
        report.stage
        for report in reports
        if report.parent_failure_id == primary.failure_id
    } == expected
    assert all(report.request_id == stream.request_id for report in reports)
    assert "private" not in repr(reports) + repr(events)


@pytest.mark.parametrize("with_reply", [True, False])
async def test_missing_responses_id_fails_before_store_write(
    tmp_path: Path, with_reply: bool, monkeypatch: pytest.MonkeyPatch
):
    model = ScriptedModel([
        ModelStep(
            output=[assistant_message("Example")] if with_reply else [],
            response_id=None,
        )
    ])
    reports: list[Diagnostic] = []
    store = SQLiteThreadStore(tmp_path / "missing-id.db")
    stage = AsyncMock()
    commit = AsyncMock()
    monkeypatch.setattr(store, "stage_model_exchange", stage)
    monkeypatch.setattr(store, "commit_model_reply", commit)
    server = Server(
        Agent(name="Example", model=model),
        store=store,
        memory="responses",
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("Example")), OWNER)
    assert isinstance(stream, StreamingResult)
    await run(stream, TurnState.FAILED)
    (report,) = reports
    assert report.stage is Stage.NORMALIZE_MODEL_EXCHANGE
    assert report.code is FailureCode.AGENT
    stage.assert_not_awaited()
    commit.assert_not_awaited()


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("source", ["model", "hook"])
async def test_reused_tripwire_is_not_a_new_rejection(tmp_path, delivery, source):
    @input_guardrail(run_in_parallel=False)
    async def reject(ctx, agent, data):
        return GuardrailFunctionOutput(
            output_info="private detail", tripwire_triggered=True
        )

    config = RunConfig(tracing_disabled=True)
    with pytest.raises(InputGuardrailTripwireTriggered) as previous:
        await Runner.run(
            Agent(name="First", model=ScriptedModel(), input_guardrails=[reject]),
            "Example",
            run_config=config,
        )

    class FailingHook(AgentHooks):
        async def on_start(self, context, agent) -> None:
            raise previous.value

    reports: list[Diagnostic] = []
    server = Server(
        Agent(
            name="Second",
            model=ScriptedModel([ModelStep(error=previous.value)]),
            hooks=FailingHook() if source == "hook" else None,
            output_guardrails=[allow_text],
        ),
        store=SQLiteThreadStore(tmp_path / "reused.db"),
        delivery=delivery,
        on_diagnostic=reports.append,
        run_config=config,
    )
    stream = await server.execute(CreateThread(input=message("Example")), OWNER)
    assert isinstance(stream, StreamingResult)
    async with asyncio.timeout(5):
        events = await run(stream, TurnState.FAILED)
    (report,) = reports
    assert report.stage is (Stage.AGENT_MODEL if source == "model" else Stage.RUN_AGENT)
    assert report.recovery is Recovery.VERIFY
    assert report.outcome is Outcome.UNCONFIRMED
    assert "private detail" not in repr(events) + repr(report)
