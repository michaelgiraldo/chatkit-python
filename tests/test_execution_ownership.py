"""Check authority at dispatch even when another worker cannot signal this one."""

import asyncio
from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, RunConfig, function_tool
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_approval_handoffs import pause
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan import Server
from turnspan.diagnostics import Diagnostic, Stage
from turnspan.errors import CustomStreamError, FailureCode
from turnspan.events import ErrorEvent
from turnspan.operations import AddUserMessage, CreateThread, DeleteThread
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState


async def interrupt(path: Path, stream: StreamingResult, change: str):
    assert stream.thread_id and stream.turn_id
    store = SQLiteThreadStore[RequestContext](path)
    peer = Server(Agent(name="Other", model=ScriptedModel([])), store=store)
    if change == "delete":
        await peer.execute(DeleteThread(thread_id=stream.thread_id), OWNER)
        return None
    if change == "cancel":
        return await store.finish_turn(
            stream.thread_id, stream.turn_id, TurnOutcome.CANCELLED, OWNER
        )
    newer = await peer.execute(
        AddUserMessage(thread_id=stream.thread_id, input=message("New")), OWNER
    )
    assert isinstance(newer, StreamingResult)
    await newer.aclose()
    return TurnState.SUPERSEDED


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("change", ["replace", "delete", "cancel"])
@pytest.mark.parametrize("step", ["parallel", "inflight", "handoff"])
async def test_peer_stops_new_work(
    tmp_path: Path,
    change: str,
    step: str,
    delivery: Literal["streaming", "reviewed_text"],
):
    path = tmp_path / "owner.db"
    reports: list[Diagnostic] = []
    started = []
    settled = []

    @function_tool
    async def mark() -> str:
        started.append("mark")
        if step == "inflight":
            # This call has already started. Only subsequent work can be prevented.
            settled.append(await interrupt(path, stream, change))
        return "done"

    async def respond(_):
        if step == "inflight":
            return ModelStep(output=[function_call("mark", {}, call_id="one")])
        settled.append(await interrupt(path, stream, change))
        if step == "handoff":
            return ModelStep(
                output=[function_call("transfer_to_other", {}, call_id="transfer")]
            )
        return ModelStep(
            output=[
                function_call("mark", {}, call_id="one"),
                function_call("mark", {}, call_id="two"),
            ]
        )

    model = ScriptedModel([
        ModelStep(responder=respond),
        [assistant_message("obsolete")],
    ])
    other = ScriptedModel([[assistant_message("obsolete")]])
    server = Server(
        Agent(
            name="First",
            model=model,
            tools=[mark],
            handoffs=[Agent(name="Other", model=other)],
        ),
        store=SQLiteThreadStore[RequestContext](path),
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True, output_guardrails=[allow_text]),
        on_diagnostic=reports.append,
    )
    result = await server.execute(CreateThread(input=message("Start")), OWNER)
    assert isinstance(result, StreamingResult)
    stream: StreamingResult = result
    async with asyncio.timeout(10):
        events = [event async for event in stream]
    assert started == (["mark"] if step == "inflight" else [])
    assert len(model.calls) == 1 and not other.calls
    assert settled == [stream.final_state]
    assert not reports
    assert not any(isinstance(e, ErrorEvent) for e in events)


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("block_at", [1, 2], ids=["restore", "tool"])
async def test_resumed_tool_checks_the_successor_after_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delivery: Literal["streaming", "reviewed_text"],
    block_at: int,
):
    path = tmp_path / "approval.db"
    invoked = []

    @function_tool(needs_approval=True)
    async def record() -> str:
        invoked.append("record")
        return "ok"

    def build(model: ScriptedModel):
        return Server(
            Agent(
                name="First",
                model=model,
                tools=[record],
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](path),
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, parent = await pause(
        build(ScriptedModel([[function_call("record", {}, call_id="save")]]))
    )
    model = ScriptedModel([[assistant_message("obsolete")]])
    worker = build(model)
    (review,) = await worker.pending_reviews(
        thread, parent, OWNER, summarize=lambda c: c.tool_name or "call"
    )
    stream = await worker.resume_approval(thread, parent, {review: True}, OWNER)
    check = worker.store.require_running_turn
    checks = []

    async def race(thread_id, turn_id, context, **kwargs):
        checks.append(turn_id)
        if len(checks) == block_at:
            # First check authorizes the restored run. The next check
            # must authorize the pending local tool before it can execute.
            await interrupt(path, stream, "replace")
        await check(thread_id, turn_id, context, **kwargs)

    monkeypatch.setattr(worker.store, "require_running_turn", race)
    await run(stream, TurnState.SUPERSEDED)
    assert checks == [stream.turn_id] * block_at
    assert not invoked and not model.calls


@pytest.mark.parametrize("failing_check", [1, 2])
async def test_dispatch_fails_closed_on_unavailable_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_check: int
):
    reports: list[Diagnostic] = []
    started = []

    @function_tool
    async def mark() -> str:
        started.append("mark")
        return "ok"

    store = SQLiteThreadStore[RequestContext](tmp_path / "store.db")
    check = store.require_running_turn
    checks = 0

    async def fail(*args, **kwargs):
        nonlocal checks
        checks += 1
        if checks == failing_check:
            raise CustomStreamError("private store error", allow_retry=True)
        await check(*args, **kwargs)

    monkeypatch.setattr(store, "require_running_turn", fail)
    model = ScriptedModel([[function_call("mark", {}, call_id="one")]])
    server = Server(
        Agent(name="First", model=model, tools=[mark]),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
    )
    stream = await server.execute(CreateThread(input=message("Start")), OWNER)
    assert isinstance(stream, StreamingResult)
    events = await run(stream, TurnState.FAILED)
    assert not started and len(model.calls) == failing_check - 1
    (error,) = [event for event in events if isinstance(event, ErrorEvent)]
    assert not error.allow_retry and "private store error" not in str(events)
    (report,) = reports
    assert report.stage is Stage.CHECK_TURN_OWNERSHIP
    assert report.code is FailureCode.STORAGE


async def test_shared_agent_keeps_each_callers_authority(tmp_path: Path):
    """Completing a different request must not revoke an active turn."""
    waiting = asyncio.Event()
    resume = asyncio.Event()
    started = []

    @function_tool
    async def mark() -> str:
        started.append("mark")
        return "ok"

    async def slow(_):
        waiting.set()
        await resume.wait()
        return ModelStep(output=[function_call("mark", {}, call_id="one")])

    model = ScriptedModel([
        ModelStep(responder=slow),
        [assistant_message("Separate visitor")],
        [assistant_message("First visitor")],
    ])
    server = Server(
        Agent(name="Shared", model=model, tools=[mark]),
        store=SQLiteThreadStore[RequestContext](tmp_path / "shared.db"),
        run_config=RunConfig(tracing_disabled=True),
    )
    first = await server.execute(CreateThread(input=message("Start")), OWNER)
    assert isinstance(first, StreamingResult)
    async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
        requests.create_task(run(first))
        await waiting.wait()
        second = await server.execute(
            CreateThread(input=message("Another")),
            RequestContext(user_id="other"),
        )
        assert isinstance(second, StreamingResult)
        await run(second)
        resume.set()
    assert started == ["mark"]


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_interrupted_attempt_cannot_publish_late_output(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    path = tmp_path / "interrupted.db"
    reports = []
    peer = Server(Agent(name="Recovery"), store=SQLiteThreadStore[RequestContext](path))

    async def late_answer(_):
        assert stream.thread_id and stream.turn_id
        await peer.interrupt_execution(stream.thread_id, stream.turn_id, OWNER)
        return ModelStep(output=[assistant_message("obsolete")])

    server = Server(
        Agent(name="First", model=ScriptedModel([ModelStep(responder=late_answer)])),
        store=SQLiteThreadStore[RequestContext](path),
        delivery=delivery,
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True, output_guardrails=[allow_text]),
    )
    opened = await server.execute(CreateThread(input=message("Start")), OWNER)
    assert isinstance(opened, StreamingResult)
    stream: StreamingResult = opened
    events = await run(stream, TurnState.FAILED)
    assert "obsolete" not in str(events)
    assert not reports and not any(isinstance(e, ErrorEvent) for e in events)
