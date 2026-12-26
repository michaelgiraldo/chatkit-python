"""The browser transcript and private model history have different readers."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx2
import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    OpenAIResponsesModel,
    RunConfig,
    RunResultStreaming,
    StopAtTools,
    ToolOutputText,
    function_tool,
    output_guardrail,
)
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext

from tests._types import RequestContext
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream
from turnspan.agent_input import InputConverter
from turnspan.agents import AgentContext
from turnspan.errors import ConflictError
from turnspan.events import ErrorEvent
from turnspan.memory import ModelHistory
from turnspan.models import (
    EndOfTurnItem,
    InferenceOptions,
    Thread,
    UserMessageInput,
    UserMessageTextContent,
)
from turnspan.operations import (
    AddUserMessage,
    ClientToolCallbackResult,
    CreateThread,
    DeleteThread,
    ReadThread,
    ResumeClientTool,
    RetryResponse,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState

OWNER = RequestContext(user_id="owner")


@output_guardrail
async def allow_text(ctx, agent, output: str):
    return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)


def message(text: str) -> UserMessageInput:
    return UserMessageInput(
        content=[UserMessageTextContent(text=text)],
        attachments=[],
        inference_options=InferenceOptions(),
    )


async def run(stream: StreamingResult, expected: TurnState = TurnState.COMPLETED):
    events = [event async for event in stream]
    assert stream.final_state is expected
    if expected != TurnState.FAILED:
        assert not any(isinstance(event, ErrorEvent) for event in events)
    return events


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_model_filter_leaves_structured_tool_history_intact(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    @function_tool
    async def lookup() -> list[ToolOutputText]:
        return [ToolOutputText(text="Full result"), ToolOutputText(text="Detail")]

    def tool_result(items):
        (output,) = [
            item["output"]
            for item in items
            if item.get("type") == "function_call_output"
        ]
        return output

    def shorten(data):
        if any(i.get("type") == "function_call_output" for i in data.model_data.input):
            tool_result(data.model_data.input)[0]["text"] = "Summary"
        return data.model_data

    def reopen(model: ScriptedModel, config: RunConfig):
        return Server(
            Agent(
                name="Memory",
                model=model,
                tools=[lookup],
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "thread.db"),
            delivery=delivery,
            run_config=config,
        )

    first = ScriptedModel([
        [function_call("lookup", {}, call_id="lookup")],
        [assistant_message("Saved.")],
    ])
    app = reopen(
        first, RunConfig(tracing_disabled=True, call_model_input_filter=shorten)
    )
    start = await app.execute(CreateThread(input=message("Look up")), OWNER)
    assert isinstance(start, StreamingResult) and start.thread_id
    events = await run(start)
    assert "Full result" not in str(events)
    assert [part["text"] for part in tool_result(first.calls[-1].input)] == [
        "Summary",
        "Detail",
    ]

    # Reopen without the request filter. The saved output must still be complete.
    recall = ScriptedModel([[assistant_message("Recalled.")]])
    restarted = reopen(recall, RunConfig(tracing_disabled=True))
    replay = await restarted.execute(
        AddUserMessage(thread_id=start.thread_id, input=message("Recall")), OWNER
    )
    assert isinstance(replay, StreamingResult)
    await run(replay)
    assert [part["text"] for part in tool_result(recall.calls[0].input)] == [
        "Full result",
        "Detail",
    ]


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_native_tool_memory_survives_restart_and_earlier_retry(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    path = tmp_path / "thread.db"
    secret = "PRIVATE_TOOL_FACT"

    @function_tool
    async def lookup() -> str:
        """Look up a synthetic fact."""
        return secret

    def reopen(model: ScriptedModel):
        return Server(
            Agent(
                name="Memory",
                model=model,
                tools=[lookup],
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](path),
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
        )

    first = ScriptedModel([
        [function_call("lookup", {}, call_id="call_lookup")],
        [assistant_message("Saved.")],
    ])
    server = reopen(first)
    start = await server.execute(
        CreateThread(input=message("remember the lookup")), OWNER
    )
    assert isinstance(start, StreamingResult) and start.thread_id
    thread = start.thread_id
    events = await run(start)
    assert secret not in str(events)
    for index in range(24):
        await server.store.add_thread_item(
            thread,
            EndOfTurnItem(
                id=f"hint-{index}", thread_id=thread, created_at=datetime.now(UTC)
            ),
            OWNER,
        )

    follow = ScriptedModel([[assistant_message("second answer")]])
    server = reopen(follow)
    second = await server.execute(
        AddUserMessage(thread_id=thread, input=message("recall it")), OWNER
    )
    assert isinstance(second, StreamingResult)
    events = await run(second)
    second_message = next(
        event.item.id
        for event in events
        if event.type == "thread.item.done" and event.item.type == "user_message"
    )
    snapshot = json.dumps(follow.calls[0].input)
    assert all(
        part in snapshot
        for part in ("remember the lookup", secret, "function_call_output", "recall it")
    )
    visible = await server.execute(ReadThread(thread_id=thread), OWNER)
    assert secret not in str(visible)
    assert "hint-0" not in snapshot

    third = ScriptedModel([[assistant_message("obsolete answer")]])
    added = await reopen(third).execute(
        AddUserMessage(thread_id=thread, input=message("obsolete question")), OWNER
    )
    assert isinstance(added, StreamingResult)
    await run(added)
    retry_model = ScriptedModel([[assistant_message("replacement")]])
    retry = await reopen(retry_model).execute(
        RetryResponse(thread_id=thread, item_id=second_message), OWNER
    )
    assert isinstance(retry, StreamingResult)
    await run(retry)
    assert retry_model.calls[0].input == follow.calls[0].input

    next_model = ScriptedModel([[assistant_message("followed replacement")]])
    last = await reopen(next_model).execute(
        AddUserMessage(thread_id=thread, input=message("continue")), OWNER
    )
    assert isinstance(last, StreamingResult)
    await run(last)
    branch = json.dumps(next_model.calls[0].input)
    assert secret in branch and "replacement" in branch
    assert "obsolete" not in branch and "second answer" not in branch
    await server.execute(DeleteThread(thread_id=thread), OWNER)
    with closing(sqlite3.connect(path)) as db, db:
        for table in ("model_exchanges", "model_message_parents"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


@pytest.mark.parametrize("removed_type", ["user_message", "assistant_message"])
async def test_sqlite_item_removal_preserves_model_input_after_restart(
    tmp_path: Path, removed_type: str
):
    path = tmp_path / "history.sqlite"

    def reopen(model: ScriptedModel):
        return Server(
            Agent(name="History", model=model),
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(tracing_disabled=True),
        )

    server = reopen(ScriptedModel([[assistant_message("Original reply.")]]))
    stream = await server.execute(
        CreateThread(input=message("Original question.")), OWNER
    )
    assert isinstance(stream, StreamingResult) and stream.thread_id
    thread = stream.thread_id
    await run(stream)
    visible = await server.execute(ReadThread(thread_id=thread), OWNER)
    assert isinstance(visible, Thread)
    removed = next(item for item in visible.items.data if item.type == removed_type)
    await server.store.delete_thread_item(thread, removed.id, OWNER)

    model = ScriptedModel([[assistant_message("Follow-up reply.")]])
    restarted = reopen(model)
    visible = await restarted.execute(ReadThread(thread_id=thread), OWNER)
    assert isinstance(visible, Thread)
    assert [item.type for item in visible.items.data] == [
        kind for kind in ("user_message", "assistant_message") if kind != removed_type
    ]
    continuation = await restarted.execute(
        AddUserMessage(thread_id=thread, input=message("Continue.")), OWNER
    )
    assert isinstance(continuation, StreamingResult)
    await run(continuation)
    saved_input = json.dumps(model.calls[0].input)
    assert "Original question." in saved_input and "Original reply." in saved_input


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_approved_native_exchange_on_next_turn_after_two_restarts(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    calls = []

    @function_tool(needs_approval=True)
    async def lookup() -> str:
        """Return the value only after review."""
        calls.append(True)
        return "PRIVATE_APPROVED_RESULT"

    def reopen(model: ScriptedModel):
        return Server(
            Agent(
                name="Approved",
                model=model,
                tools=[lookup],
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "db"),
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
        )

    start_model = ScriptedModel([
        [assistant_message("earlier answer")],
        [function_call("lookup", {}, call_id="call_approval")],
    ])
    server = reopen(start_model)
    first = await server.execute(CreateThread(input=message("earlier question")), OWNER)
    assert isinstance(first, StreamingResult) and first.thread_id
    thread = first.thread_id
    await run(first)
    pause = await server.execute(
        AddUserMessage(thread_id=thread, input=message("perform lookup")), OWNER
    )
    assert isinstance(pause, StreamingResult) and pause.turn_id
    await run(pause, TurnState.WAITING)
    assert calls == []

    resumed = reopen(ScriptedModel([[assistant_message("Done.")]]))
    store = SQLiteThreadStore[RequestContext](tmp_path / "db")
    (review,) = await store.load_pending_approval(thread, pause.turn_id, OWNER)
    receipt = await resumed.approve(thread, pause.turn_id, {review: True}, OWNER)
    if delivery == "reviewed_text":
        # A streaming worker may be unable to honor the saved review policy.
        for memory in ("local", "responses"):
            worker = Server(
                Agent(name="Approved", model=ScriptedModel([]), tools=[lookup]),
                store=store,
                memory=memory,
                run_config=RunConfig(tracing_disabled=True),
            )
            with pytest.raises(ValueError, match="Reviewed text delivery"):
                await worker.continue_approval(thread, receipt.turn_id, OWNER)
            assert (
                await store.load_turn_state(thread, receipt.turn_id, OWNER)
                == TurnState.ACCEPTED
            )
            assert not calls
    events = await run(await resumed.continue_approval(thread, receipt.turn_id, OWNER))
    assert calls == [True] and "PRIVATE_APPROVED_RESULT" not in str(events)
    model = ScriptedModel([[assistant_message("Follow-up")]])
    reopened = reopen(model)
    follow = await reopened.execute(
        AddUserMessage(thread_id=thread, input=message("what happened?")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    inputs = json.dumps(model.calls[0].input)
    assert "PRIVATE_APPROVED_RESULT" in inputs
    assert inputs.count("perform lookup") == inputs.count("earlier question") == 1


async def test_responses_uses_original_parent_on_retry_after_restart(tmp_path: Path):
    requests = []

    def provider(request: httpx2.Request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=responses_stream(len(requests)),
        )

    async with mock_client(provider) as client:

        def reopen():
            return Server(
                Agent(name="Chain", model=OpenAIResponsesModel("synthetic", client)),
                store=SQLiteThreadStore[RequestContext](tmp_path / "db"),
                memory="responses",
                run_config=RunConfig(tracing_disabled=True),
            )

        first = await reopen().execute(CreateThread(input=message("first")), OWNER)
        assert isinstance(first, StreamingResult) and first.thread_id
        thread = first.thread_id
        await run(first)
        second = await reopen().execute(
            AddUserMessage(thread_id=thread, input=message("second")), OWNER
        )
        assert isinstance(second, StreamingResult)
        second_id = next(
            event.item.id
            for event in await run(second)
            if event.type == "thread.item.done" and event.item.type == "user_message"
        )
        third = await reopen().execute(
            AddUserMessage(thread_id=thread, input=message("third")), OWNER
        )
        assert isinstance(third, StreamingResult)
        await run(third)
        retry = await reopen().execute(
            RetryResponse(thread_id=thread, item_id=second_id), OWNER
        )
        assert isinstance(retry, StreamingResult)
        await run(retry)
        assert [body.get("previous_response_id") for body in requests] == [
            None,
            "resp_1",
            "resp_2",
            "resp_1",
        ]
        assert all(
            body["store"] is True and len(body["input"]) == 1 for body in requests
        )


async def test_native_guardrail_failures_and_stale_writes_never_publish(tmp_path: Path):
    @output_guardrail
    async def review(ctx, agent, output: str):
        return GuardrailFunctionOutput(
            output_info=None, tripwire_triggered=output == "rejected secret"
        )

    model = ScriptedModel([
        [assistant_message("rejected secret")],
        [assistant_message("public")],
    ])
    agent = Agent(name="Review", model=model, output_guardrails=[review])
    store = SQLiteThreadStore[RequestContext](tmp_path / "db")
    with pytest.raises(ValueError, match="guardrails"):
        Server(agent, store=store, memory="responses")
    server = Server(
        agent,
        store=store,
        delivery="reviewed_text",
        run_config=RunConfig(tracing_disabled=True),
    )
    first = await server.execute(CreateThread(input=message("rejected request")), OWNER)
    assert isinstance(first, StreamingResult) and first.thread_id
    await run(first, TurnState.FAILED)
    second = await server.execute(
        AddUserMessage(thread_id=first.thread_id, input=message("next")), OWNER
    )
    assert isinstance(second, StreamingResult)
    await run(second)
    assert "rejected" not in json.dumps(model.calls[-1].input)
    await store.begin_turn(first.thread_id, "old", OWNER)
    await store.start_turn(first.thread_id, "old", OWNER)
    await store.stage_model_exchange(
        first.thread_id,
        "old",
        ModelHistory(items=[{"role": "user", "content": "obsolete"}]),
        OWNER,
    )
    await store.begin_turn(first.thread_id, "fresh", OWNER)
    assert (
        await store.finish_turn(first.thread_id, "old", TurnOutcome.COMPLETED, OWNER)
        == TurnState.SUPERSEDED
    )
    await store.start_turn(first.thread_id, "fresh", OWNER)
    with pytest.raises(ConflictError):
        await store.stage_model_exchange(first.thread_id, "old", ModelHistory(), OWNER)
    with pytest.raises(ConflictError):
        await store.load_model_history(
            first.thread_id,
            "fresh",
            RequestContext(user_id="another"),
            max_exchanges=None,
        )
    history = await store.load_model_history(
        first.thread_id, "fresh", OWNER, max_exchanges=None
    )
    assert "obsolete" not in str(history.items) and "public" in str(history.items)


async def test_new_inputs_use_the_authenticated_converter_for_each_request(
    tmp_path: Path,
):
    contexts = []

    def converter(context: RequestContext) -> InputConverter:
        contexts.append(context.user_id)
        return InputConverter()

    model = ScriptedModel([[assistant_message("Done")] for _ in range(2)])
    server = Server(
        Agent(name="Scoped", model=model),
        store=SQLiteThreadStore[RequestContext](tmp_path / "db"),
        input_converter=converter,
        run_config=RunConfig(tracing_disabled=True),
    )
    for user_id in ("first-owner", "second-owner"):
        stream = await server.execute(
            CreateThread(input=message(user_id)), RequestContext(user_id=user_id)
        )
        assert isinstance(stream, StreamingResult)
        await run(stream)
    assert contexts == [
        "first-owner",
        "second-owner",
    ] and "first-owner" not in json.dumps(model.calls[1].input)


@pytest.mark.parametrize("memory", ["local", "responses"])
@pytest.mark.parametrize("callback_memory", ["local", "responses"])
async def test_native_callback_history_survives_restart_between_each_step(
    tmp_path: Path,
    memory: Literal["local", "responses"],
    callback_memory: Literal["local", "responses"],
    monkeypatch: pytest.MonkeyPatch,
):
    requests = []
    normalizations = 0
    original = RunResultStreaming.to_input_list

    def count_normalizations(self, *args, **kwargs):
        nonlocal normalizations
        if kwargs.get("mode") == "normalized":
            normalizations += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(RunResultStreaming, "to_input_list", count_normalizations)

    def provider(request: httpx2.Request):
        requests.append(json.loads(request.content))
        index = len(requests)
        stream = (
            client_tool_stream("responses", index, '{"source":"example"}')
            if index == 2
            else responses_stream(index)
        )
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, text=stream
        )

    @function_tool
    async def client_read(
        tool: ToolContext[AgentContext[RequestContext]], source: str
    ) -> None:
        """Ask for data from the browser."""
        tool.context.request_client_tool(
            tool, name="read", arguments={"source": source}
        )

    @function_tool
    async def server_lookup() -> str:
        """Retrieve a private value."""
        return "private sibling"

    async with mock_client(provider) as client:

        def reopen(policy: Literal["local", "responses"]):
            agent = Agent[AgentContext[RequestContext]](
                name="Callbacks",
                model=OpenAIResponsesModel("synthetic", client),
                tools=[client_read, server_lookup],
                tool_use_behavior=StopAtTools(stop_at_tool_names=[client_read.name]),
            )
            return Server(
                agent,
                store=SQLiteThreadStore[RequestContext](tmp_path / "db"),
                memory=policy,
                client_tool_continuation=callback_memory,
                run_config=RunConfig(tracing_disabled=True),
            )

        first = await reopen(memory).execute(
            CreateThread(input=message("Original context")), OWNER
        )
        assert isinstance(first, StreamingResult) and first.thread_id
        thread = first.thread_id
        await run(first)
        normalizations = 0
        pending = await reopen(memory).execute(
            AddUserMessage(thread_id=thread, input=message("Consult tools")), OWNER
        )
        assert isinstance(pending, StreamingResult)
        events = await run(pending, TurnState.WAITING)
        pending_id = next(
            event.item.id
            for event in events
            if event.type == "thread.item.done"
            and event.item.type == "client_tool_call"
        )
        assert normalizations == 1
        invocation = await SQLiteThreadStore[RequestContext](
            tmp_path / "db"
        ).load_client_tool_invocation(thread, pending_id, OWNER)
        saved = invocation.model_continuation
        assert saved is not None and saved.exchange is not None
        assert saved.version == 2
        assert "Original context" not in invocation.model_dump_json()
        assert invocation.model_dump_json().count("private sibling") == 1
        assert json.loads(saved.payload)["type"] == callback_memory
        assert "items" not in json.loads(saved.payload)
        resumed = await reopen(memory).execute(
            ResumeClientTool(
                thread_id=thread,
                result=ClientToolCallbackResult(
                    item_id=pending_id, output="browser observation"
                ),
            ),
            OWNER,
        )
        assert isinstance(resumed, StreamingResult)
        await run(resumed)
        next_turn = await reopen(memory).execute(
            AddUserMessage(thread_id=thread, input=message("Continue")), OWNER
        )
        assert isinstance(next_turn, StreamingResult)
        await run(next_turn)
        local = await reopen("local").execute(
            AddUserMessage(thread_id=thread, input=message("Local follow-up")), OWNER
        )
        assert isinstance(local, StreamingResult)
        await run(local)
    assert requests[1].get("previous_response_id") == (
        "resp_1" if memory == "responses" else None
    )
    assert requests[2].get("previous_response_id") == (
        "resp_tool_2" if callback_memory == "responses" else None
    )
    assert requests[3].get("previous_response_id") == (
        "resp_3" if memory == "responses" else None
    )
    assert requests[4].get("previous_response_id") is None
    native = json.dumps(requests[4]["input"])
    for text in (
        "Original context",
        "Consult tools",
        "private sibling",
        "browser observation",
        "Local follow-up",
    ):
        assert native.count(text) == 1, (text, native)


async def test_local_budget_counts_complete_exchanges(tmp_path: Path):
    model = ScriptedModel([
        [assistant_message("first answer")],
        [assistant_message("second answer")],
        [assistant_message("third answer")],
    ])
    server = Server(
        Agent(name="Budget", model=model),
        store=SQLiteThreadStore[RequestContext](tmp_path / "db"),
        max_exchanges=1,
        run_config=RunConfig(tracing_disabled=True),
    )
    first = await server.execute(CreateThread(input=message("first question")), OWNER)
    assert isinstance(first, StreamingResult) and first.thread_id
    await run(first)
    for question in ("second question", "third question"):
        stream = await server.execute(
            AddUserMessage(thread_id=first.thread_id, input=message(question)), OWNER
        )
        assert isinstance(stream, StreamingResult)
        await run(stream)
    final = json.dumps(model.calls[-1].input)
    assert all(
        text in final for text in ("second question", "second answer", "third question")
    )
    assert "first" not in final


async def test_existing_version_one_thread_retries_without_importing_browser_rows(
    tmp_path: Path,
):
    path = tmp_path / "migration"

    def reopen(model):
        return Server(
            Agent(name="Migration", model=model),
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(tracing_disabled=True),
        )

    server = reopen(ScriptedModel([[assistant_message("historical answer")]]))
    start = await server.execute(
        CreateThread(input=message("historical question")), OWNER
    )
    assert isinstance(start, StreamingResult) and start.thread_id
    thread = start.thread_id
    events = await run(start)
    target = next(
        e.item.id
        for e in events
        if e.type == "thread.item.done" and e.item.type == "user_message"
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE model_message_parents")
        db.execute("DROP TABLE model_exchanges")
        db.execute("PRAGMA user_version=1")
    fresh = ScriptedModel([
        [assistant_message("current answer")],
        [assistant_message("retried answer")],
    ])
    migrated = reopen(fresh)
    assert "historical answer" in str(
        await migrated.execute(ReadThread(thread_id=thread), OWNER)
    )
    add = await migrated.execute(
        AddUserMessage(thread_id=thread, input=message("current question")), OWNER
    )
    assert isinstance(add, StreamingResult)
    await run(add)
    retry = await migrated.execute(
        RetryResponse(thread_id=thread, item_id=target), OWNER
    )
    assert isinstance(retry, StreamingResult)
    await run(retry)
    assert len(fresh.calls[0].input) == len(fresh.calls[1].input) == 1
    assert "current question" in str(fresh.calls[0].input)
    assert "historical question" in str(fresh.calls[1].input)


async def test_widget_prompt_and_form_continue_native_exchange_after_restart(
    tmp_path: Path,
):
    from turnspan.actions import IncomingAction
    from turnspan.models import StructuredInputFreeform
    from turnspan.operations import (
        StreamWidgetAction,
        StructuredInputAnswerSubmission,
        StructuredInputSubmission,
        SubmitForm,
    )
    from turnspan.turns import RunAgent, ShowForm

    path = tmp_path / "widget.db"

    async def recommend(turn):
        assert turn.context == OWNER
        return RunAgent("Offer a private recommendation")

    async def show_form(turn):
        assert turn.context == OWNER
        yield ShowForm([
            StructuredInputFreeform(
                id="size", question="Which size?", description="Size"
            )
        ])

    def reopen(model):
        return Server(
            Agent(name="Widget", model=model),
            store=SQLiteThreadStore[RequestContext](path),
            stream_actions={"recommend": recommend, "show_form": show_form},
            run_config=RunConfig(tracing_disabled=True),
        )

    stream = await reopen(
        ScriptedModel([[assistant_message("Initial answer")]])
    ).execute(CreateThread(input=message("Initial question")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id
    thread = stream.thread_id
    await run(stream)

    advice = ScriptedModel([[assistant_message("Recommendation")]])
    triggered = await reopen(advice).execute(
        StreamWidgetAction(thread_id=thread, action=IncomingAction(type="recommend")),
        OWNER,
    )
    assert isinstance(triggered, StreamingResult)
    await run(triggered)
    advice_input = json.dumps(advice.calls[0].input)
    assert (
        "Initial question" in advice_input
        and "Offer a private recommendation" in advice_input
    )
    ui_only = ScriptedModel([])
    form = await reopen(ui_only).execute(
        StreamWidgetAction(thread_id=thread, action=IncomingAction(type="show_form")),
        OWNER,
    )
    assert isinstance(form, StreamingResult)
    events = await run(form, TurnState.WAITING)
    assert not ui_only.calls
    form_id = next(
        event.item.id
        for event in events
        if event.type == "thread.item.done" and event.item.type == "structured_input"
    )

    answer = ScriptedModel([[assistant_message("Form acknowledged")]])
    submitted = await reopen(answer).execute(
        SubmitForm(
            thread_id=thread,
            item_id=form_id,
            input=StructuredInputSubmission(
                answers={"size": StructuredInputAnswerSubmission(values=["Medium"])}
            ),
        ),
        OWNER,
    )
    assert isinstance(submitted, StreamingResult)
    await run(submitted)
    form_input = json.dumps(answer.calls[0].input)
    for part in (
        "Initial question",
        "Offer a private recommendation",
        "Which size?",
        "Medium",
    ):
        assert part in form_input
    next_model = ScriptedModel([[assistant_message("Follow-up")]])
    follow = await reopen(next_model).execute(
        AddUserMessage(thread_id=thread, input=message("Continue")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    native = json.dumps(next_model.calls[0].input)
    assert (
        native.count("Medium") == 1
        and native.count("Offer a private recommendation") == 1
    )


@pytest.mark.parametrize("response_id", [None, "__fake_id__"])
async def test_provider_mode_rejects_missing_and_placeholder_parents(
    tmp_path: Path, response_id: str | None
):
    model = ScriptedModel([
        ModelStep(
            output=[assistant_message("Unusable parent")], response_id=response_id
        )
    ])
    store = SQLiteThreadStore[RequestContext](tmp_path / "provider.db")
    server = Server(
        Agent(name="Provider", model=model),
        store=store,
        memory="responses",
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("First")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id
    await run(stream, TurnState.FAILED)
    await store.begin_turn(stream.thread_id, "reader", OWNER)
    await store.start_turn(stream.thread_id, "reader", OWNER)
    assert (
        await store.load_model_history(
            stream.thread_id, "reader", OWNER, max_exchanges=None
        )
        == ModelHistory()
    )
