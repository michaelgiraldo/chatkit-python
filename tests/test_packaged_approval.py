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

from chatkit.agents import AgentContext, AgentResponder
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
from chatkit.store import ConflictError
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

        decisions = {
            "call_client_read_1": True,
            "call_server_lookup_1": False,
        }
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
