"""The final browser reply, native exchange and turn state share one commit."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunConfig,
    function_tool,
    output_guardrail,
)
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext

from tests._types import RequestContext
from tests.helpers.mock_store import seed_thread
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.actions import IncomingAction
from turnspan.agents import AgentContext
from turnspan.events import ClientEffectEvent, ProgressUpdateEvent
from turnspan.models import AssistantMessageItem, ThreadMetadata
from turnspan.operations import AddUserMessage, CreateThread, StreamWidgetAction
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import RunAgent, TextReply, TurnOutcome, TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_close_on_final_done_preserves_native_history(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    path = tmp_path / "chat.db"
    outcomes = []

    async def finished(turn, outcome):
        outcomes.append(outcome)

    def reopen(model):
        return Server(
            Agent(name="Agent", model=model, output_guardrails=[allow_text]),
            store=SQLiteThreadStore[RequestContext](path),
            on_turn_finished=finished,
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
        )

    server = reopen(ScriptedModel([[assistant_message("Visible verdict.")]]))
    stream = await server.execute(CreateThread(input=message("First question.")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    deltas = []
    async for event in stream:
        if event.type == "thread.item.updated":
            deltas.append(event)
        if event.type == "thread.item.done" and isinstance(
            event.item, AssistantMessageItem
        ):
            assert event.item.content[0].text == "Visible verdict."
            break
    else:
        pytest.fail("Missing final assistant reply")
    assert bool(deltas) == (delivery == "streaming")
    restarted = reopen(model := ScriptedModel([[assistant_message("Follow-up.")]]))
    assert (
        await restarted.store.load_turn_state(stream.thread_id, stream.turn_id, OWNER)
        is TurnState.COMPLETED
    )
    await stream.aclose()
    assert stream.final_state is TurnState.COMPLETED
    assert outcomes == [TurnOutcome.COMPLETED]

    follow = await restarted.execute(
        AddUserMessage(thread_id=stream.thread_id, input=message("Next?")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    private = json.dumps(model.calls[0].input)
    assert "Visible verdict." in private and "First question." in private


@pytest.mark.parametrize(
    "queued",
    [ProgressUpdateEvent(text="Looking up"), ClientEffectEvent(name="refresh")],
    ids=["progress", "effect"],
)
async def test_close_on_final_done_with_queued_tool_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    queued: ProgressUpdateEvent | ClientEffectEvent,
):
    # Force the SDK stream to win the race. The real tool queue then drains
    # after the final response.output_item.done, independent of scheduling.
    def model_first(model_events, context_events, *, on_abort, result):
        return model_events

    monkeypatch.setattr("turnspan._agent_stream._merge_generators", model_first)

    @function_tool
    async def lookup(tool: ToolContext[AgentContext]) -> str:
        """Look up a synthetic fact."""
        await tool.context.emit(queued)
        return "private fact"

    path = tmp_path / "queued.db"

    def reopen(model: ScriptedModel):
        return Server(
            Agent(name="Agent", model=model, tools=[lookup]),
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(tracing_disabled=True),
        )

    model = ScriptedModel([
        [
            assistant_message("Checking."),
            function_call("lookup", {}, call_id="lookup_1"),
        ],
        [assistant_message("Found it.")],
    ])
    server = reopen(model)
    stream = await server.execute(CreateThread(input=message("Question.")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    seen = []
    async with stream:
        async for event in stream:
            if (
                event.type == "thread.item.updated"
                and event.update.type == "assistant_message.content_part.text_delta"
            ):
                seen.append(event.update.delta)
            elif event == queued:
                seen.append("queued")
            elif event.type == "thread.item.done" and isinstance(
                event.item, AssistantMessageItem
            ):
                state = await server.store.load_turn_state(
                    stream.thread_id, stream.turn_id, OWNER
                )
                seen.append((event.item.content[0].text, state))
                if event.item.content[0].text == "Found it.":
                    break
        else:
            pytest.fail("Missing final assistant reply")

    assert stream.final_state is TurnState.COMPLETED
    assert seen == [
        "Checking.",
        ("Checking.", TurnState.RUNNING),
        "Found it.",
        "queued",
        ("Found it.", TurnState.COMPLETED),
    ]
    restarted = reopen(next_model := ScriptedModel([[assistant_message("Next.")]]))
    assert (
        await restarted.store.load_turn_state(stream.thread_id, stream.turn_id, OWNER)
        is TurnState.COMPLETED
    )
    saved = await restarted.store.load_thread_items(
        stream.thread_id, None, 10, "asc", OWNER
    )
    assert [
        item.content[0].text
        for item in saved.data
        if isinstance(item, AssistantMessageItem)
    ] == ["Checking.", "Found it."]
    assert "private fact" not in str(saved)
    follow = await restarted.execute(
        AddUserMessage(thread_id=stream.thread_id, input=message("Next?")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    history = json.dumps(next_model.calls[0].input)
    for value in (
        "Question.",
        "Checking.",
        "function_call_output",
        "private fact",
        "Found it.",
    ):
        assert value in history


async def test_next_turn_after_cancel_uses_only_completed_native_history(
    tmp_path: Path,
):
    path = tmp_path / "chat.db"

    def reopen(model):
        return Server(
            Agent(name="Agent", model=model),
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(tracing_disabled=True),
        )

    server = reopen(ScriptedModel([[assistant_message("An interrupted answer.")]]))
    stream = await server.execute(CreateThread(input=message("First question.")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id
    async with stream:
        async for event in stream:
            if (
                event.type == "thread.item.updated"
                and event.update.type == "assistant_message.content_part.text_delta"
            ):
                break
        else:
            pytest.fail("Expected text before cancellation")
    assert stream.final_state is TurnState.CANCELLED

    restarted = reopen(model := ScriptedModel([[assistant_message("Next answer.")]]))
    saved = await restarted.store.load_thread_items(
        stream.thread_id, None, 10, "asc", OWNER
    )
    assert [item.type for item in saved.data] == ["user_message", "assistant_message"]
    partial = saved.data[-1]
    assert isinstance(partial, AssistantMessageItem) and partial.content[0].text

    follow = await restarted.execute(
        AddUserMessage(thread_id=stream.thread_id, input=message("Next question.")),
        OWNER,
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    assert model.calls[0].input == [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Next question."}],
        }
    ]


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_close_on_guardrail_error_records_failed_turn(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    @output_guardrail
    async def reject(ctx, agent, output: str):
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=True)

    outcomes = []

    async def finished(turn, outcome):
        outcomes.append(outcome)

    path = tmp_path / "chat.db"
    server = Server(
        Agent(
            name="Agent",
            model=ScriptedModel([[assistant_message("A synthetic candidate.")]]),
            output_guardrails=[reject],
        ),
        store=SQLiteThreadStore[RequestContext](path),
        on_turn_finished=finished,
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("Question.")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    async with stream:
        async for event in stream:
            if event.type == "error":
                break
        else:
            pytest.fail("Expected a guardrail error")

    reopened = SQLiteThreadStore[RequestContext](path)
    assert (
        await reopened.load_turn_state(stream.thread_id, stream.turn_id, OWNER)
        is TurnState.FAILED
    )
    assert stream.final_state is TurnState.FAILED
    assert outcomes == [TurnOutcome.FAILED]


@pytest.mark.parametrize("close_on_error", [False, True])
async def test_atomic_reply_rolls_back_if_settling_fails(
    tmp_path: Path, close_on_error: bool, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "chat.db"
    store = SQLiteThreadStore[RequestContext](path)
    server = Server(
        Agent(
            name="Agent",
            model=ScriptedModel([[assistant_message("Checked.")]]),
            output_guardrails=[allow_text],
        ),
        store=store,
        delivery="reviewed_text",
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("Question.")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER refuse_completion BEFORE UPDATE ON thread_turns
                      WHEN NEW.state = 'completed' BEGIN SELECT RAISE(ABORT, 'simulated store failure'); END""")
    events = []
    async with stream:
        async for event in stream:
            events.append(event)
            if event.type == "error":
                assert "IntegrityError" in caplog.text
                if close_on_error:
                    break
    assert stream.final_state is TurnState.FAILED
    assert (
        await store.load_turn_state(stream.thread_id, stream.turn_id, OWNER)
        is TurnState.FAILED
    )
    (failure,) = [entry for entry in caplog.records if entry.name == "turnspan"]
    assert "IntegrityError" in failure.getMessage()
    assert failure.__dict__["turnspan_stage"] == "commit_model_reply"
    assert failure.__dict__["turnspan_turn_id"] == stream.turn_id
    assert failure.exc_info is None
    assert "simulated store failure" not in caplog.text
    assert "simulated store failure" not in str(events)
    assert all(
        e.type != "thread.item.done" or not isinstance(e.item, AssistantMessageItem)
        for e in events
    )
    assert any(e.type == "error" for e in events)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM model_exchanges").fetchone() == (0,)
    items = await store.load_thread_items(stream.thread_id, None, 10, "asc", OWNER)
    assert [i.type for i in items.data] == ["user_message"]


async def test_embedded_agent_can_finish_before_the_widget_action(tmp_path: Path):
    from datetime import UTC, datetime

    model = ScriptedModel([
        [assistant_message("Model answer.")],
        [assistant_message("Next.")],
    ])
    store = SQLiteThreadStore[RequestContext](tmp_path / "action.db")
    thread = ThreadMetadata(id="thread", created_at=datetime.now(UTC))
    await seed_thread(store, thread, OWNER)

    async def action(_turn):
        yield RunAgent("Model input.")
        yield TextReply("App follow-up.")

    server = Server(
        Agent(name="Agent", model=model),
        store=store,
        stream_actions={"ask": action},
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(
        StreamWidgetAction(thread_id=thread.id, action=IncomingAction(type="ask")),
        OWNER,
    )
    assert isinstance(stream, StreamingResult)
    replies = [
        e.item.content[0].text
        for e in await run(stream)
        if e.type == "thread.item.done" and isinstance(e.item, AssistantMessageItem)
    ]
    assert replies == ["Model answer.", "App follow-up."]
    follow = await server.execute(
        AddUserMessage(thread_id=thread.id, input=message("Next?")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    private = json.dumps(model.calls[1].input)
    assert "Model answer." in private and "App follow-up." not in private


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_provider_task_cancellation_marks_live_turn_failed(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    caplog: pytest.LogCaptureFixture,
):
    async def interrupted(_call):
        raise asyncio.CancelledError("private provider detail")

    path = tmp_path / "interrupted.sqlite"
    store = SQLiteThreadStore[RequestContext](path)
    model = ScriptedModel([
        ModelStep(responder=interrupted),
        [assistant_message("Recovered.")],
    ])
    server = Server(
        Agent(name="Agent", model=model, output_guardrails=[allow_text]),
        store=store,
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(
        CreateThread(input=message("Interrupted question.")), OWNER
    )
    assert isinstance(stream, StreamingResult) and stream.thread_id
    events = [event async for event in stream]
    assert sum(event.type == "error" for event in events) == 1
    assert stream.final_state is TurnState.FAILED
    assert any(
        getattr(record, "turnspan_stage", None) == "run_agent"
        for record in caplog.records
    )
    assert "private provider detail" not in caplog.text
    next_turn = await server.execute(
        AddUserMessage(thread_id=stream.thread_id, input=message("Next question.")),
        OWNER,
    )
    assert isinstance(next_turn, StreamingResult)
    await run(next_turn)
    assert model.calls[1].input == [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Next question."}],
        }
    ]
