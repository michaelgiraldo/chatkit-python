import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Literal, cast
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    RunContextWrapper,
    Runner,
    function_tool,
    output_guardrail,
)
from pydantic import ValidationError

from tests._types import RequestContext
from tests.helpers.agent_stream import resume_agent_response
from tests.helpers.mock_store import SQLiteStore
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream
from tests.helpers.server import DEFAULT_CONTEXT
from tests.helpers.turn_server import RecordingServer, create_thread
from turnspan._agent_stream import stream_agent_response
from turnspan._approval_inputs import ApprovalInputs
from turnspan.agents import AgentContext
from turnspan.errors import (
    ConflictError,
    CustomStreamError,
    InvalidOperationError,
)
from turnspan.events import (
    ErrorEvent,
    StreamOptionsEvent,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
)
from turnspan.models import AssistantMessageItem, ThreadMetadata
from turnspan.protocol import encode_message
from turnspan.requests import ThreadGetByIdParams, ThreadsGetByIdReq
from turnspan.server import Server
from turnspan.store import ApprovalThreadStore, ThreadStore
from turnspan.turns import (
    ApprovalCheckpoint,
    ApprovalRequired,
    ApprovalTurn,
    Turn,
    TurnOutcome,
    TurnState,
    _RunEvent,
)


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_approval_pause_saves_private_state_and_resumes_after_review(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    calls: list[str] = []
    emitted_checkpoints: list[ApprovalCheckpoint] = []
    reviewed: list[str] = []
    provider_calls = 0

    @output_guardrail
    async def check_answer(
        _context: RunContextWrapper[AgentContext], _agent: Agent, output: str
    ) -> GuardrailFunctionOutput:
        reviewed.append(output)
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @function_tool(needs_approval=True)
    async def client_read(source: str) -> str:
        """Read an example selection."""
        calls.append("client_read")
        return source

    @function_tool(needs_approval=True)
    async def server_lookup() -> str:
        """Look up the example value."""
        calls.append("server_lookup")
        return "found"

    provider_streams = iter([
        client_tool_stream("responses", 1, '{"source":"example"}'),
        responses_stream(2),
    ])

    def provider(request: httpx2.Request) -> httpx2.Response:
        nonlocal provider_calls
        provider_calls += 1
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=next(provider_streams),
        )

    async with mock_client(provider) as client:
        agent = Agent(
            name="Example",
            model=OpenAIResponsesModel("gpt-6-luna", client),
            model_settings=ModelSettings(store=False),
            tools=[client_read, server_lookup],
            output_guardrails=[check_answer],
        )
        run_config = RunConfig(tracing_disabled=True)

        async def respond(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
            context = AgentContext(
                thread=turn.thread,
                store=server.store,
                request_context=turn.context,
                resume_from=None,
            )
            if isinstance(turn.input, ApprovalTurn):
                response = resume_agent_response(
                    context,
                    agent,
                    turn.input.checkpoint,
                    turn.input.decisions,
                    run_config=run_config,
                )
            else:
                result = Runner.run_streamed(
                    agent, "Hello", context=context, run_config=run_config
                )
                response = stream_agent_response(context, result, delivery=delivery)
            async with aclosing(response) as events:
                async for event in events:
                    if isinstance(event, ApprovalRequired):
                        emitted_checkpoints.append(event.checkpoint)
                    yield event

        server = RecordingServer(tmp_path, respond, agent=agent)
        events = await server.consume(create_thread())
        ((turn, outcome, _),) = server.finished
        assert outcome is TurnOutcome.WAITING
        assert (
            await server.store.load_turn_state(turn.thread.id, turn.id, turn.context)
            is TurnState.WAITING
        )
        assert calls == []
        assert reviewed == []
        (checkpoint,) = emitted_checkpoints
        assert checkpoint.sdk_version == version("openai-agents")
        assert checkpoint.delivery == delivery
        assert len(set(checkpoint.pending_review_ids)) == 2
        assert all(
            review_id.startswith("review_")
            for review_id in checkpoint.pending_review_ids
        )
        # Reopen the independently persisted checkpoint before the review.
        server.store = SQLiteStore(tmp_path / "turns.sqlite")
        assert isinstance(server.store, ApprovalThreadStore)
        assert (
            await server.store.load_pending_approval(
                turn.thread.id, turn.id, turn.context
            )
            == checkpoint.pending_review_ids
        )
        assert "synthetic-opaque-reasoning" in checkpoint.payload
        assert "synthetic-opaque-reasoning" not in repr(checkpoint)
        assert "synthetic-opaque-reasoning" not in repr(ApprovalRequired(checkpoint))
        with pytest.raises(ValidationError) as exc:
            ApprovalCheckpoint.model_validate_json(checkpoint.payload)
        assert "synthetic-opaque-reasoning" not in str(exc.value)
        thread = await server.process(
            ThreadsGetByIdReq(params=ThreadGetByIdParams(thread_id=turn.thread.id)),
            DEFAULT_CONTEXT,
        )
        assert isinstance(thread, ThreadMetadata)
        browser_messages = [encode_message(item) for item in [*events, thread]]
        assert all(
            b"synthetic-opaque-reasoning" not in message
            and b"pending_review_ids" not in message
            and all(
                review_id.encode() not in message
                for review_id in checkpoint.pending_review_ids
            )
            for message in browser_messages
        )
        if delivery == "reviewed_text":
            assert all(b"check the selection" not in m for m in browser_messages)

        context = AgentContext(
            thread=turn.thread,
            store=server.store,
            request_context=turn.context,
            resume_from=None,
        )
        first, second = checkpoint.pending_review_ids
        decisions = {first: True, second: False}
        assert provider_calls == 1
        mismatched_checkpoint = checkpoint.model_copy(
            update={"pending_review_ids": (second, first)}
        )
        async with aclosing(
            resume_agent_response(
                context, agent, mismatched_checkpoint, decisions, run_config=run_config
            )
        ) as events:
            with pytest.raises(ValueError, match="does not match its pending reviews"):
                await anext(events)
        for invalid in (
            {first: True},
            {**decisions, "unexpected": False},
            {**decisions, second: 1},
        ):
            async with aclosing(
                resume_agent_response(
                    context,
                    agent,
                    checkpoint,
                    cast("dict[str, bool]", invalid),
                    run_config=run_config,
                )
            ) as events:
                with pytest.raises(
                    ValueError, match="one boolean decision for each pending review ID"
                ):
                    await anext(events)
        assert calls == []
        assert provider_calls == 1

        with pytest.raises(InvalidOperationError, match="one boolean decision"):
            await server.resume_approval(
                thread.id, turn.id, {first: True}, turn.context
            )
        async with await server.resume_approval(
            thread.id, turn.id, decisions, turn.context
        ) as resumed:
            assert resumed.turn_id is not None
            assert (
                await server.store.load_turn_state(
                    thread.id, resumed.turn_id, turn.context
                )
                is TurnState.ACCEPTED
            )
            async with await server.resume_approval(
                thread.id, turn.id, decisions, turn.context
            ) as duplicate:
                assert duplicate.turn_id == resumed.turn_id
                first_frame = await anext(resumed)
                assert [event async for event in duplicate] == []
                assert (
                    await server.store.load_turn_state(
                        thread.id, resumed.turn_id, turn.context
                    )
                    is TurnState.RUNNING
                )
            resumed_events = [first_frame, *[event async for event in resumed]]
        resumed_turn, outcome, _ = server.finished[-1]
        assert isinstance(resumed_turn.input, ApprovalTurn)
        assert resumed_turn.input.parent_turn_id == turn.id
        assert resumed_turn.input.checkpoint == checkpoint
        assert resumed_turn.input.decisions == decisions
        assert "synthetic-opaque-reasoning" not in repr(resumed_turn.input)
        assert outcome is TurnOutcome.COMPLETED
        assert (
            await server.store.load_turn_state(thread.id, resumed_turn.id, turn.context)
            is TurnState.COMPLETED
        )
        (reply,) = [
            event.item
            for event in resumed_events
            if isinstance(event, ThreadItemDoneEvent)
            and isinstance(event.item, AssistantMessageItem)
        ]
        assert [part.text for part in reply.content] == ["Example reply"]
        assert await server.store.load_item(thread.id, reply.id, turn.context) == reply
        if delivery == "reviewed_text":
            assert [
                event
                for event in resumed_events
                if not isinstance(event, StreamOptionsEvent)
            ] == [ThreadItemDoneEvent(item=reply)]
        else:
            assert any(
                isinstance(event, ThreadItemUpdatedEvent) for event in resumed_events
            )
        assert calls == ["client_read"]
        assert reviewed == ["Example reply"]
        assert provider_calls == 2


@pytest.mark.parametrize("error", ["unconfigured", "write_failed", "custom"])
async def test_turn_fails_when_approval_checkpoint_cannot_be_saved(
    tmp_path: Path, error: str, monkeypatch: pytest.MonkeyPatch
):
    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        yield ApprovalRequired(
            ApprovalCheckpoint(
                sdk_version=version("openai-agents"),
                payload="private-checkpoint",
                pending_review_ids=("example-review",),
                review_binding="0" * 64,
                delivery="streaming",
            )
        )

    async def fail_pause(
        thread_id: str,
        turn_id: str,
        checkpoint: ApprovalCheckpoint,
        context: RequestContext,
    ) -> None:
        if error == "custom":
            raise CustomStreamError(f"Unable to save {checkpoint.payload}")
        raise OSError("example storage failure")

    server = RecordingServer(tmp_path, respond)
    if error == "unconfigured":
        server.store = Mock(spec=ThreadStore, wraps=server.store)
    else:
        monkeypatch.setattr(server.store, "pause_for_approval", fail_pause)
    events = await server.consume(create_thread())
    assert isinstance(events[-1], ErrorEvent) and not events[-1].allow_retry
    assert events[-1].message and "Check" in events[-1].message
    ((_, outcome, _),) = server.finished
    assert outcome is TurnOutcome.FAILED
    assert all(b"private-checkpoint" not in encode_message(event) for event in events)


@pytest.mark.parametrize("supersede", [False, True])
async def test_approval_becomes_claimable_only_after_responder_closes(
    tmp_path: Path, supersede: bool
):
    closing = asyncio.Event()
    finish_close = asyncio.Event()
    ran_past_pause = False
    checkpoint = ApprovalCheckpoint(
        sdk_version=version("openai-agents"),
        payload='{"input_guardrail_results": []}',
        pending_review_ids=("example-review",),
        review_binding="0" * 64,
        delivery="streaming",
    )

    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        nonlocal ran_past_pause
        try:
            yield ApprovalRequired(checkpoint)
            ran_past_pause = True
        finally:
            closing.set()
            await finish_close.wait()

    agent = Agent(name="Responder")
    policy = ApprovalInputs.capture(agent, None)
    checkpoint = checkpoint.model_copy(
        update={"input_binding": policy.binding(checkpoint)}
    )
    server = RecordingServer(tmp_path, respond, agent=agent)
    assert isinstance(server.store, ApprovalThreadStore)
    async with await server.open_stream(create_thread()) as stream:
        assert stream.thread_id and stream.turn_id

        async def consume() -> None:
            async for _ in stream:
                pass

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(consume())
            try:
                await asyncio.wait_for(closing.wait(), timeout=5)
                assert (
                    await server.store.load_turn_state(
                        stream.thread_id, stream.turn_id, DEFAULT_CONTEXT
                    )
                    is TurnState.RUNNING
                )
                with pytest.raises(ConflictError):
                    await server.store.load_pending_approval(
                        stream.thread_id, stream.turn_id, DEFAULT_CONTEXT
                    )
                if supersede:
                    await server.store.begin_turn(
                        stream.thread_id, "newer", DEFAULT_CONTEXT
                    )
            finally:
                finish_close.set()

        assert not ran_past_pause
        if supersede:
            assert stream.final_state is TurnState.SUPERSEDED
            with pytest.raises(ConflictError):
                await server.store.load_pending_approval(
                    stream.thread_id, stream.turn_id, DEFAULT_CONTEXT
                )
        else:
            assert stream.final_state is TurnState.WAITING
            assert (
                await server.store.load_pending_approval(
                    stream.thread_id, stream.turn_id, DEFAULT_CONTEXT
                )
                == checkpoint.pending_review_ids
            )
            async with await server.resume_approval(
                stream.thread_id,
                stream.turn_id,
                {"example-review": True},
                DEFAULT_CONTEXT,
            ) as continuation:
                pass
            assert continuation.final_state is TurnState.ACCEPTED
            receipt = await server.approve(
                stream.thread_id,
                stream.turn_id,
                {"example-review": True},
                DEFAULT_CONTEXT,
            )
            assert receipt.turn_id == continuation.turn_id
            assert receipt.state is TurnState.ACCEPTED
        assert len(server.received) == 1


async def test_cancelling_delivery_after_approval_commit_keeps_review_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    committed = asyncio.Event()
    checkpoint = ApprovalCheckpoint(
        sdk_version=version("openai-agents"),
        payload='{"input_guardrail_results": []}',
        pending_review_ids=("example-review",),
        review_binding="0" * 64,
        delivery="streaming",
    )

    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        yield ApprovalRequired(checkpoint)

    server = RecordingServer(tmp_path, respond)
    assert isinstance(server.store, ApprovalThreadStore)
    original_pause = server.store.pause_for_approval

    async def pause_then_wait(
        thread_id: str,
        turn_id: str,
        checkpoint: ApprovalCheckpoint,
        context: RequestContext,
    ) -> None:
        await original_pause(thread_id, turn_id, checkpoint, context)
        committed.set()
        await asyncio.Future[None]()

    monkeypatch.setattr(server.store, "pause_for_approval", pause_then_wait)
    async with asyncio.TaskGroup() as tasks:
        delivery = tasks.create_task(server.consume(create_thread()))
        await asyncio.wait_for(committed.wait(), timeout=5)
        delivery.cancel()
    assert delivery.cancelled()
    ((turn, outcome, _),) = server.finished
    assert outcome is TurnOutcome.WAITING
    assert (
        await server.store.load_pending_approval(turn.thread.id, turn.id, turn.context)
        == checkpoint.pending_review_ids
    )


@pytest.mark.parametrize("stage", ["claim_approval", "load_accepted_approval"])
@pytest.mark.parametrize("expected", [False, True])
async def test_approval_store_errors_at_the_python_boundary(
    tmp_path, monkeypatch, caplog, stage, expected
):
    store = SQLiteStore(tmp_path / "review.sqlite3")
    server = Server(Agent(name="review"), store=store)
    thread = ThreadMetadata(id="thread", created_at=datetime.now(UTC))
    await store.begin_turn(thread.id, "turn", DEFAULT_CONTEXT, create_thread=thread)
    error = (
        ConflictError("private decisions") if expected else OSError("private decisions")
    )
    monkeypatch.setattr(store, stage, AsyncMock(side_effect=error))
    operation = (
        server.resume_approval(thread.id, "turn", {"review": True}, DEFAULT_CONTEXT)
        if stage == "claim_approval"
        else server.continue_approval(thread.id, "turn", DEFAULT_CONTEXT)
    )
    with pytest.raises(type(error)) as caught:
        await operation
    assert caught.value is error
    failures = [record for record in caplog.records if record.name == "turnspan"]
    if expected:
        assert not failures
    else:
        (failure,) = failures
        assert failure.turnspan_stage == stage
        assert failure.turnspan_exception_type == "OSError"
        assert failure.exc_info is None
        assert "private decisions" not in failure.getMessage()
