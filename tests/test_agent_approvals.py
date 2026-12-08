from collections.abc import AsyncIterator
from contextlib import aclosing
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal, cast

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

from chatkit.actions import Action, IncomingAction
from chatkit.agents import AgentContext, resume_agent_response, stream_agent_response
from chatkit.errors import CustomStreamError, ErrorCode
from chatkit.events import (
    ErrorEvent,
    StreamOptionsEvent,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
)
from chatkit.models import AssistantMessageItem, ThreadMetadata, WidgetItem
from chatkit.protocol import encode_message
from chatkit.requests import (
    ThreadCustomActionParams,
    ThreadGetByIdParams,
    ThreadsCustomActionReq,
    ThreadsGetByIdReq,
)
from chatkit.turns import (
    ApprovalCheckpoint,
    ApprovalRequired,
    ResponderEvent,
    Turn,
    TurnOutcome,
    TurnState,
)
from tests._types import RequestContext
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream
from tests.helpers.server import DEFAULT_CONTEXT
from tests.helpers.turn_server import RecordingServer, create_thread


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_approval_pause_saves_private_state_and_resumes_after_review(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    calls: list[str] = []
    saved: dict[tuple[str, str, str], str] = {}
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

    class Server(RecordingServer):
        async def save_approval_checkpoint(
            self,
            thread: ThreadMetadata,
            turn_id: str,
            checkpoint: ApprovalCheckpoint,
            context: RequestContext,
        ) -> None:
            saved[context.user_id, thread.id, turn_id] = checkpoint.model_dump_json()

        def action(
            self,
            thread: ThreadMetadata,
            action: Action[str, Any],
            sender: WidgetItem | None,
            context: RequestContext,
            *,
            turn_id: str,
        ) -> AsyncIterator[ResponderEvent]:
            assert action.type == "review_approval"
            return resume_agent_response(
                AgentContext(
                    thread=thread,
                    store=self.store,
                    request_context=context,
                    resume_from=None,
                ),
                agent,
                claimed_checkpoint,
                decisions,
                run_config=run_config,
            )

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

        async def respond(turn: Turn[RequestContext]) -> AsyncIterator[ResponderEvent]:
            context = AgentContext(
                thread=turn.thread,
                store=server.store,
                request_context=turn.context,
                resume_from=None,
            )
            result = Runner.run_streamed(
                agent, "Hello", context=context, run_config=run_config
            )
            async with aclosing(
                stream_agent_response(context, result, delivery=delivery)
            ) as events:
                async for event in events:
                    yield event

        server = Server(tmp_path, respond)
        events = await server.consume(create_thread())
        ((turn, outcome, _),) = server.finished
        assert outcome is TurnOutcome.WAITING
        assert (
            await server.store.load_turn_state(turn.thread.id, turn.id, turn.context)
            is TurnState.WAITING
        )
        assert calls == []
        assert reviewed == []
        checkpoint_key = (turn.context.user_id, turn.thread.id, turn.id)
        persisted = saved[checkpoint_key]
        checkpoint = ApprovalCheckpoint.model_validate_json(persisted)
        assert checkpoint.model_dump_json() == persisted
        assert checkpoint.sdk_version == version("openai-agents")
        assert checkpoint.delivery == delivery
        assert checkpoint.pending_call_ids == (
            "call_client_read_1",
            "call_server_lookup_1",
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
            and b"pending_call_ids" not in message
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
        first, second = checkpoint.pending_call_ids
        decisions = {first: True, second: False}
        assert provider_calls == 1
        mismatched_checkpoint = checkpoint.model_copy(
            update={"pending_call_ids": (first, "unexpected")}
        )
        async with aclosing(
            resume_agent_response(
                context, agent, mismatched_checkpoint, decisions, run_config=run_config
            )
        ) as events:
            with pytest.raises(
                ValueError, match="does not match its pending tool call IDs"
            ):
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
                    ValueError, match="one boolean decision for each pending tool call"
                ):
                    await anext(events)
        assert calls == []
        assert provider_calls == 1

        claimed_checkpoint = ApprovalCheckpoint.model_validate_json(
            saved.pop(checkpoint_key)
        )
        resumed_events = await server.consume(
            ThreadsCustomActionReq(
                params=ThreadCustomActionParams(
                    thread_id=thread.id,
                    action=IncomingAction(type="review_approval", payload=None),
                )
            )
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
    tmp_path: Path, error: str
):
    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[ResponderEvent]:
        yield ApprovalRequired(
            ApprovalCheckpoint(
                sdk_version=version("openai-agents"),
                payload="private-checkpoint",
                pending_call_ids=("call_1",),
                delivery="streaming",
            )
        )

    class FailingServer(RecordingServer):
        async def save_approval_checkpoint(
            self,
            thread: ThreadMetadata,
            turn_id: str,
            checkpoint: ApprovalCheckpoint,
            context: RequestContext,
        ) -> None:
            if error == "custom":
                raise CustomStreamError(f"Unable to save {checkpoint.payload}")
            raise OSError("example storage failure")

    server = (RecordingServer if error == "unconfigured" else FailingServer)(
        tmp_path, respond
    )
    events = await server.consume(create_thread())
    assert events[-1] == ErrorEvent(code=ErrorCode.STREAM_ERROR, allow_retry=True)
    ((_, outcome, _),) = server.finished
    assert outcome is TurnOutcome.FAILED
    assert all(b"private-checkpoint" not in encode_message(event) for event in events)
