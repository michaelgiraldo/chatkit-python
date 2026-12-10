from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import httpx2
import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    RunContextWrapper,
    function_tool,
    output_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from chatkit.agents import AgentContext, AgentResponder
from chatkit.errors import InvalidOperationError
from chatkit.events import ThreadItemDoneEvent, ThreadItemUpdatedEvent
from chatkit.models import (
    AssistantMessageItem,
    InferenceOptions,
    UserMessageInput,
    UserMessageTextContent,
)
from chatkit.operations import CreateThread
from chatkit.server import ChatKitServer, StreamingResult
from chatkit.sqlite import SQLiteThreadStore
from chatkit.store import ApprovalThreadStore, ConflictError
from chatkit.turns import TurnState
from tests._types import RequestContext
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_packaged_approval_survives_lost_response_and_reopen(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    database = tmp_path / "turnspan.sqlite3"
    requester = RequestContext(user_id="approval-owner")
    executed: list[str] = []
    reviewed: list[str] = []
    requests: list[httpx2.Request] = []
    provider_streams: Iterator[str] = iter([
        client_tool_stream("responses", 1, '{"source":"example"}'),
        responses_stream(2),
    ])

    @function_tool(needs_approval=True)
    async def client_read(source: str) -> str:
        """Read an example selection."""
        executed.append(source)
        return source

    @function_tool(needs_approval=True)
    async def server_lookup() -> str:
        """Read an example value."""
        executed.append("rejected call")
        return "value"

    @output_guardrail
    async def check_answer(
        _context: RunContextWrapper[AgentContext[RequestContext]],
        _agent: Agent,
        output: str,
    ) -> GuardrailFunctionOutput:
        reviewed.append(output)
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    def provider(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=next(provider_streams),
        )

    async with mock_client(provider) as client:

        def reopen(
            policy: Literal["streaming", "reviewed_text"] = delivery,
        ) -> ChatKitServer[RequestContext]:
            store = SQLiteThreadStore[RequestContext](database)
            agent = Agent[AgentContext[RequestContext]](
                name="Approval example",
                model=OpenAIResponsesModel("gpt-6-luna", client),
                model_settings=ModelSettings(store=False),
                tools=[client_read, server_lookup],
                output_guardrails=[check_answer],
            )
            responder = AgentResponder(
                agent,
                run_config=RunConfig(tracing_disabled=True),
                delivery=policy,
            )
            return ChatKitServer(store, responder=responder.bind(store))

        server = reopen()
        original = await server.execute(
            CreateThread(
                input=UserMessageInput(
                    content=[UserMessageTextContent(text="Read the selection")],
                    attachments=[],
                    inference_options=InferenceOptions(),
                )
            ),
            requester,
        )
        assert isinstance(original, StreamingResult)
        async for _ in original:
            pass
        assert original.final_state is TurnState.WAITING
        assert original.thread_id and original.turn_id
        thread_id, parent_turn_id = original.thread_id, original.turn_id
        assert len(requests) == 1
        assert executed == []

        assert isinstance(server.store, ApprovalThreadStore)
        read, lookup = await server.store.load_pending_approval(
            thread_id, parent_turn_id, requester
        )
        decisions = {read: True, lookup: False}
        receipt = await server.approve(thread_id, parent_turn_id, decisions, requester)
        assert receipt.parent_turn_id == parent_turn_id
        assert receipt.state is TurnState.ACCEPTED
        unused_stream = await server.continue_approval(
            thread_id, receipt.turn_id, requester
        )
        await unused_stream.aclose()
        assert len(requests) == 1
        assert executed == []

        # A new app instance reads the approved successor and private payload
        # from disk. Use a different delivery default to check the saved policy.
        restarted = reopen(
            "streaming" if delivery == "reviewed_text" else "reviewed_text"
        )
        assert (
            await restarted.approve(thread_id, parent_turn_id, decisions, requester)
            == receipt
        )
        continuation = await restarted.continue_approval(
            thread_id, receipt.turn_id, requester
        )
        events = [event async for event in continuation]
        assert continuation.final_state is TurnState.COMPLETED
        (reply,) = [
            event.item
            for event in events
            if isinstance(event, ThreadItemDoneEvent)
            and isinstance(event.item, AssistantMessageItem)
        ]
        assert reply.content[0].text == "Example reply"
        assert any(isinstance(event, ThreadItemUpdatedEvent) for event in events) is (
            delivery == "streaming"
        )
        assert len(requests) == 2
        assert executed == ["example"]
        assert reviewed == ["Example reply"]

        final_receipt = await restarted.approve(
            thread_id, parent_turn_id, decisions, requester
        )
        assert final_receipt.turn_id == receipt.turn_id
        assert final_receipt.state is TurnState.COMPLETED
        with pytest.raises(ConflictError):
            await restarted.continue_approval(thread_id, receipt.turn_id, requester)
        assert len(requests) == 2
        assert executed == ["example"]


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_nested_review_separates_reused_provider_call_ids(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    database = tmp_path / "nested.sqlite3"
    requester = RequestContext(user_id="approval-owner")
    executed: list[str] = []

    @function_tool(needs_approval=True)
    async def record(branch: str) -> str:
        """Record which synthetic branch was approved."""
        executed.append(branch)
        return branch

    @output_guardrail
    async def check_answer(
        _context: RunContextWrapper[AgentContext[RequestContext]],
        _agent: Agent,
        _output: str,
    ) -> GuardrailFunctionOutput:
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    def reopen(*, resuming: bool) -> ChatKitServer[RequestContext]:
        def child(branch: str) -> Agent[AgentContext[RequestContext]]:
            return Agent(
                name=branch,
                tools=[record],
                model=ScriptedModel(
                    [[assistant_message(f"{branch} completed")]]
                    if resuming
                    else [
                        [function_call("record", {"branch": branch}, call_id="shared")]
                    ]
                ),
            )

        agent = Agent[AgentContext[RequestContext]](
            name="Approval router",
            tools=[
                child(branch).as_tool(
                    tool_name=branch,
                    tool_description=f"Run the {branch} branch.",
                )
                for branch in ("left", "right")
            ],
            model=ScriptedModel(
                [[assistant_message("Both reviews processed")]]
                if resuming
                else [
                    [
                        function_call("left", {"input": "go"}, call_id="delegate-left"),
                        function_call(
                            "right", {"input": "go"}, call_id="delegate-right"
                        ),
                    ]
                ]
            ),
            output_guardrails=[check_answer],
        )
        store = SQLiteThreadStore[RequestContext](database)
        responder = AgentResponder(
            agent, run_config=RunConfig(tracing_disabled=True), delivery=delivery
        )
        return ChatKitServer(store, responder=responder.bind(store))

    server = reopen(resuming=False)
    original = await server.execute(
        CreateThread(
            input=UserMessageInput(
                content=[UserMessageTextContent(text="Run both branches")],
                attachments=[],
                inference_options=InferenceOptions(),
            )
        ),
        requester,
    )
    assert isinstance(original, StreamingResult)
    async for _ in original:
        pass
    assert original.final_state is TurnState.WAITING
    assert original.thread_id and original.turn_id
    assert executed == []

    restarted = reopen(resuming=True)
    store = restarted.store
    assert isinstance(store, ApprovalThreadStore)
    left, right = await store.load_pending_approval(
        original.thread_id, original.turn_id, requester
    )
    assert left != right
    assert left.startswith("review_") and right.startswith("review_")
    with pytest.raises(InvalidOperationError, match="one boolean decision"):
        await restarted.approve(
            original.thread_id, original.turn_id, {"shared": True}, requester
        )
    continuation = await restarted.resume_approval(
        original.thread_id, original.turn_id, {left: True, right: False}, requester
    )
    events = [event async for event in continuation]
    assert continuation.final_state is TurnState.COMPLETED
    (reply,) = [
        event.item
        for event in events
        if isinstance(event, ThreadItemDoneEvent)
        and isinstance(event.item, AssistantMessageItem)
    ]
    assert reply.content[0].text == "Both reviews processed"
    assert executed == ["left"]
