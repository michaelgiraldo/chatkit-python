"""A widget action transfers control once. Only the agent can finish its run."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from agents import Agent, RunConfig, StopAtTools
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.helpers.mock_store import seed_thread
from tests.test_approval_handoffs import record
from tests.test_callback_history import read, resume
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.actions import IncomingAction
from turnspan.diagnostics import Stage
from turnspan.events import ErrorEvent
from turnspan.models import AssistantMessageItem, ThreadMetadata
from turnspan.operations import AddUserMessage, StreamWidgetAction
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import RunAgent, ShowForm, TextReply, TurnOutcome, TurnState


async def start(server: Server) -> StreamingResult:
    thread = ThreadMetadata(id="thread", created_at=datetime.now(UTC))
    await seed_thread(server.store, thread, OWNER)
    stream = await server.execute(
        StreamWidgetAction(thread_id=thread.id, action=IncomingAction(type="ask")),
        OWNER,
    )
    assert isinstance(stream, StreamingResult)
    return stream


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("close", ["before_run", "after_answer", "drained"])
async def test_action_finishes_with_its_agent(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"], close: str
):
    outcomes = []

    async def finished(turn, outcome):
        outcomes.append(outcome)
        if close == "after_answer":
            raise RuntimeError("Example observer failure")

    async def ask(_turn):
        return RunAgent("Model input.", before=(TextReply("Starting."),))

    model = ScriptedModel([
        [assistant_message("Model answer.")],
        [assistant_message("Next.")],
    ])
    store = SQLiteThreadStore[RequestContext](tmp_path / "action.db")
    reports = []
    server = Server(
        Agent(name="Agent", model=model, output_guardrails=[allow_text]),
        store=store,
        delivery=delivery,
        stream_actions={"ask": ask},
        on_turn_finished=finished,
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await start(server)
    replies = []
    async with stream:
        async for event in stream:
            if event.type == "thread.item.done" and isinstance(
                event.item, AssistantMessageItem
            ):
                replies.append(event.item.content[0].text)
                if close == "before_run":
                    break
                if len(replies) == 2:
                    assert stream.turn_id
                    assert (
                        await store.load_turn_state("thread", stream.turn_id, OWNER)
                        is TurnState.COMPLETED
                    )
                    if close == "after_answer":
                        break
    if close == "before_run":
        assert replies == ["Starting."]
        assert not model.calls
        assert stream.final_state is TurnState.CANCELLED
        assert outcomes == [TurnOutcome.CANCELLED]
        return
    assert replies == ["Starting.", "Model answer."]
    assert stream.final_state is TurnState.COMPLETED
    assert outcomes == [TurnOutcome.COMPLETED]
    assert [r.stage for r in reports] == (
        [Stage.ON_TURN_FINISHED] if close == "after_answer" else []
    )
    follow = await server.execute(
        AddUserMessage(thread_id="thread", input=message("Next?")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    private = json.dumps(model.calls[1].input)
    assert "Model input." in private and "Model answer." in private
    assert "Starting." not in private


@pytest.mark.parametrize(
    "kind", ["approval", "browser", "timeout", "unsupported_pause"]
)
async def test_only_successful_successors_report_completion(tmp_path: Path, kind: str):
    marks = []

    async def ask(turn):
        marks.append("asked")
        return RunAgent("Ask")

    async def finished(turn, outcome):
        marks.append(outcome)

    steps = {
        "approval": [function_call("record", {}, call_id="r")],
        "browser": [function_call("read", {}, call_id="c")],
        "timeout": ModelStep(error=TimeoutError("synthetic")),
        "unsupported_pause": ModelStep(
            output=[], checkpoint_reason="reasoning_deadline_exceeded"
        ),
    }
    model = ScriptedModel([steps[kind], [assistant_message("Resumed")]])

    def reopen():
        return Server(
            Agent(
                name="Agent",
                model=model,
                tools=[record, read],
                tool_use_behavior=StopAtTools(stop_at_tool_names=["read"]),
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "handoff.db"),
            stream_actions={"ask": ask},
            on_turn_finished=finished,
            run_config=RunConfig(tracing_disabled=True),
        )

    first = await start(reopen())
    assert first.turn_id
    if kind in ("timeout", "unsupported_pause"):
        await run(first, TurnState.FAILED)
        assert marks == ["asked", TurnOutcome.FAILED]
        return
    if kind == "approval":
        await run(first, TurnState.WAITING)
        server = reopen()
        (review,) = await server.pending_reviews(
            "thread", first.turn_id, OWNER, summarize=lambda c: c.agent_name
        )
        successor = await server.resume_approval(
            "thread", first.turn_id, {review: True}, OWNER
        )
    else:
        successor = await resume(reopen(), "thread", first, "Ready")
    assert marks == ["asked", TurnOutcome.WAITING]
    await run(successor)
    assert marks == ["asked", TurnOutcome.WAITING, TurnOutcome.COMPLETED]
    assert len(model.calls) == 2


@pytest.mark.parametrize("bad", ["yielded", "return_reply", "form", "nested", "blank"])
async def test_invalid_action_stops_before_agent(tmp_path: Path, bad: str):
    marks = []

    async def legacy(turn):
        try:
            yield RunAgent("private prompt")
            marks.append("tail")
        finally:
            marks.append("closed")

    async def invalid(turn):
        if bad == "return_reply":
            return TextReply("Wrong type")
        if bad == "blank":
            return RunAgent("   ")
        disallowed: Any = ShowForm([]) if bad == "form" else RunAgent("nested")
        return RunAgent("private prompt", before=(TextReply("Skip this"), disallowed))

    handler: Any = legacy if bad == "yielded" else invalid
    model = ScriptedModel([])
    reports = []
    server = Server(
        Agent(name="Agent", model=model),
        store=SQLiteThreadStore[RequestContext](tmp_path / "invalid.db"),
        stream_actions={"ask": handler},
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    events = await run(await start(server), TurnState.FAILED)
    assert marks == (["closed"] if bad == "yielded" else [])
    assert not model.calls
    assert not any(e.type == "thread.item.done" for e in events)
    assert any(isinstance(e, ErrorEvent) for e in events)
    assert [r.stage for r in reports] == [Stage.STREAM_WIDGET_ACTION]
    assert "private prompt" not in repr(events) + repr(reports)
