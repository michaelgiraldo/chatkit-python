import json
from collections.abc import Iterator
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from agents import (
    Agent,
    AgentToolInvocation,
    FunctionTool,
    GuardrailFunctionOutput,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    RunContextWrapper,
    RunResult,
    RunResultStreaming,
    function_tool,
    output_guardrail,
    tool_namespace,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream
from turnspan.agents import AgentContext
from turnspan.errors import (
    ApprovalError,
    ConflictError,
    InvalidOperationError,
    NotFoundError,
)
from turnspan.events import ThreadItemDoneEvent, ThreadItemUpdatedEvent
from turnspan.models import (
    AssistantMessageItem,
    InferenceOptions,
    Thread,
    UserMessageInput,
    UserMessageTextContent,
)
from turnspan.operations import CreateThread, ReadThread
from turnspan.protocol import encode_message
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ApprovalThreadStore
from turnspan.turns import ToolReview, TurnState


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
        ) -> Server[RequestContext]:
            store = SQLiteThreadStore[RequestContext](database)
            agent = Agent[AgentContext[RequestContext]](
                name="Approval example",
                model=OpenAIResponsesModel("gpt-6-luna", client),
                model_settings=ModelSettings(store=False),
                tools=[client_read, server_lookup],
                output_guardrails=[check_answer],
            )
            return Server(
                agent,
                store=store,
                run_config=RunConfig(tracing_disabled=True),
                delivery=policy,
            )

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
@pytest.mark.parametrize("approved", ["left", "right"])
@pytest.mark.parametrize("namespaced", [False, True], ids=["bare", "namespaced"])
async def test_nested_review_separates_reused_provider_call_ids(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    approved: str,
    namespaced: bool,
):
    database = tmp_path / "nested.sqlite3"
    requester = RequestContext(user_id="approval-owner")
    executed: list[str] = []
    invocations: list[tuple[str, AgentToolInvocation | None]] = []

    async def extract(result: RunResult | RunResultStreaming) -> str:
        invocations.append((result.last_agent.name, result.agent_tool_invocation))
        return str(result.final_output)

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

    def reopen(
        *, resuming: bool, branches: tuple[str, ...] = ("left", "right")
    ) -> Server[RequestContext]:
        def delegate(branch: str) -> FunctionTool:
            child = Agent[AgentContext[RequestContext]](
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
            tool = child.as_tool(
                tool_name="delegate" if namespaced else branch,
                tool_description=f"Run the {branch} branch.",
                custom_output_extractor=extract,
            )
            if namespaced:
                return tool_namespace(name=branch, description=branch, tools=[tool])[0]
            return tool

        agent = Agent[AgentContext[RequestContext]](
            name="Approval router",
            tools=[delegate(branch) for branch in branches],
            model=ScriptedModel(
                [[assistant_message("Both reviews processed")]]
                if resuming
                else [
                    [
                        function_call(
                            "delegate" if namespaced else branch,
                            {"input": branch},
                            call_id=f"delegate-{branch}",
                            namespace=branch if namespaced else None,
                        )
                        for branch in ("left", "right")
                    ]
                ]
            ),
            output_guardrails=[check_answer],
        )
        store = SQLiteThreadStore[RequestContext](database)
        return Server(
            agent,
            store=store,
            run_config=RunConfig(tracing_disabled=True),
            delivery=delivery,
        )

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

    thread, parent = original.thread_id, original.turn_id
    if namespaced:
        # A different namespace cannot stand in for a missing or ambiguous route.
        for branches in (("right",), ("left", "left", "right")):
            changed = reopen(resuming=True, branches=branches)
            summarize = Mock(return_value="unused")
            with pytest.raises(ApprovalError):
                await changed.pending_reviews(
                    thread, parent, requester, summarize=summarize
                )
            summarize.assert_not_called()
    reviewer = reopen(resuming=True)
    reviews = await reviewer.pending_reviews(
        thread, parent, requester, summarize=lambda call: call.agent_name
    )
    assert sorted(reviews.values()) == ["left", "right"]
    assert all(key.startswith("review_") for key in reviews)
    with pytest.raises(InvalidOperationError, match="one boolean decision"):
        await reviewer.approve(thread, parent, {"shared": True}, requester)
    decisions = {key: branch == approved for key, branch in reversed(reviews.items())}
    receipt = await reviewer.approve(thread, parent, decisions, requester)
    assert receipt.state is TurnState.ACCEPTED

    # Simulate losing the response after persisting the decision.
    restarted = reopen(resuming=True)
    assert await restarted.approve(thread, parent, decisions, requester) == receipt
    changed = {key: not value for key, value in decisions.items()}
    with pytest.raises(ConflictError):
        await restarted.approve(thread, parent, changed, requester)
    assert executed == [] and invocations == []
    continuation = await restarted.continue_approval(thread, receipt.turn_id, requester)
    events = [event async for event in continuation]
    assert continuation.final_state is TurnState.COMPLETED
    (reply,) = [
        event.item
        for event in events
        if isinstance(event, ThreadItemDoneEvent)
        and isinstance(event.item, AssistantMessageItem)
    ]
    assert reply.content[0].text == "Both reviews processed"
    replay = await restarted.approve(thread, parent, decisions, requester)
    assert replay.turn_id == receipt.turn_id and replay.state is TurnState.COMPLETED
    with pytest.raises(ConflictError):
        await restarted.continue_approval(thread, receipt.turn_id, requester)
    assert executed == [approved]
    assert sorted(branch for branch, _ in invocations) == ["left", "right"]
    for branch, invocation in invocations:
        assert invocation is not None
        assert invocation.tool_name == ("delegate" if namespaced else branch)
        assert invocation.tool_call_id == f"delegate-{branch}"
        assert json.loads(invocation.tool_arguments) == {"input": branch}


@pytest.fixture
async def paused_labels(tmp_path: Path):
    database = tmp_path / "labels.sqlite3"
    owner = RequestContext(user_id="owner")
    executed: list[str] = []

    @function_tool(needs_approval=True)
    async def label(value: str, note: str) -> str:
        """Apply one label."""
        executed.append(value)
        return note

    def reopen(model: ScriptedModel) -> Server[RequestContext]:
        return Server(
            Agent(name="Labels", tools=[label], model=model),
            store=SQLiteThreadStore[RequestContext](database),
            run_config=RunConfig(tracing_disabled=True),
        )

    first = ScriptedModel([
        [
            function_call(
                "label",
                {"value": value, "note": "private-tool-note"},
                call_id=f"provider-{value}",
            )
            for value in ("alpha", "beta")
        ]
    ])
    paused = await reopen(first).execute(
        CreateThread(
            input=UserMessageInput(
                content=[UserMessageTextContent(text="Label both")],
                attachments=[],
                inference_options=InferenceOptions(),
            )
        ),
        owner,
    )
    assert isinstance(paused, StreamingResult)
    events = [event async for event in paused]
    assert paused.final_state is TurnState.WAITING
    assert paused.thread_id and paused.turn_id
    second = ScriptedModel([[assistant_message("Finished")]])
    scope = (paused.thread_id, paused.turn_id, owner)
    return reopen(second), scope, executed, second, events


async def test_pending_reviews_bind_same_tool_calls_after_restart(
    paused_labels, caplog: pytest.LogCaptureFixture
):
    server, scope, executed, model, events = paused_labels
    thread, parent, owner = scope

    def summarize(call: ToolReview) -> str:
        assert call.agent_name == "Labels" and call.tool_name == "label"
        assert "private-tool-note" not in repr(call)
        assert call.arguments
        value = json.loads(call.arguments)["value"]
        return {"alpha": "Apply label A", "beta": "Apply label B"}[value]

    reviews = await server.pending_reviews(*scope, summarize=summarize)
    assert set(reviews.values()) == {"Apply label A", "Apply label B"}
    assert set(reviews) == set(await server.store.load_pending_approval(*scope))
    assert await server.pending_reviews(*scope, summarize=summarize) == reviews
    assert executed == [] and not model.calls
    decisions = {
        review_id: summary == "Apply label B"
        for review_id, summary in reversed(reviews.items())
    }
    resumed = await server.resume_approval(thread, parent, decisions, owner)
    events.extend([event async for event in resumed])
    assert resumed.final_state is TurnState.COMPLETED
    assert executed == ["beta"]
    transcript = await server.execute(ReadThread(thread_id=thread), owner)
    assert isinstance(transcript, Thread)
    browser = b"".join(encode_message(item) for item in [*events, transcript])
    for private in [
        "private-tool-note",
        "provider-alpha",
        "provider-beta",
        *reviews,
        *reviews.values(),
    ]:
        assert private.encode() not in browser and private not in caplog.text
    with pytest.raises(ConflictError):
        await server.pending_reviews(*scope, summarize=summarize)


async def test_pending_reviews_require_owner_current_turn_and_bound_ids(
    paused_labels, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    server, scope, executed, model, _ = paused_labels
    thread, parent, owner = scope
    summarize = Mock(return_value="unused")
    with pytest.raises(NotFoundError):
        await server.pending_reviews(
            thread, parent, RequestContext(user_id="other"), summarize=summarize
        )
    with pytest.raises(ConflictError):
        await server.pending_reviews(thread, "other-turn", owner, summarize=summarize)

    checkpoint = await server.store.load_pending_checkpoint(*scope)
    mismatched = checkpoint.model_copy(
        update={"pending_review_ids": checkpoint.pending_review_ids[::-1]}
    )
    monkeypatch.setattr(
        server.store, "load_pending_checkpoint", AsyncMock(return_value=mismatched)
    )
    with pytest.raises(ValueError, match="does not match its pending reviews"):
        await server.pending_reviews(*scope, summarize=summarize)
    summarize.assert_not_called()
    assert any(
        getattr(r, "turnspan_stage", None) == "verify_checkpoint"
        for r in caplog.records
    )
    assert executed == [] and not model.calls


async def test_failed_review_formatter_leaves_pending_calls_private(
    paused_labels, caplog: pytest.LogCaptureFixture
):
    server, scope, executed, model, _ = paused_labels

    def fail(call: ToolReview) -> str:
        raise RuntimeError(call.arguments)

    for summarize in [fail, lambda call: " ", lambda call: call]:
        with pytest.raises(InvalidOperationError) as error:
            await server.pending_reviews(*scope, summarize=summarize)
        assert "private-tool-note" not in str(error.value)
    assert "private-tool-note" not in caplog.text
    assert [
        vars(r)["turnspan_stage"] for r in caplog.records if r.name == "turnspan"
    ] == ["format_review"] * 3
    assert await server.store.load_turn_state(*scope) is TurnState.WAITING
    assert executed == [] and not model.calls
