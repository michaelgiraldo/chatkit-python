"""A human review cannot substitute for a required agent input check."""

import asyncio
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
    input_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.errors import ConflictError
from turnspan.events import ErrorEvent
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    ("checks", "outcome"),
    [
        ("none", "pass"),
        ("agent", "pass"),
        ("agent", "cancel"),
        ("agent", "reject"),
        ("agent", "exception"),
        ("blocking", "cancel"),
        ("agent_and_config", "pass"),
        ("agent_and_config", "cancel"),
        ("same_name", "pass"),
        ("same_name", "cancel"),
    ],
)
async def test_approval_requires_completed_input_checks(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"], checks, outcome
):
    database = tmp_path / "approvals.sqlite3"
    approval_requested = asyncio.Event()
    started: list[str] = []
    executed: list[str] = []

    async def needs_approval(ctx, args, call_id) -> bool:
        approval_requested.set()
        return True

    @function_tool(needs_approval=needs_approval)
    async def record(step: str) -> str:
        """Record a synthetic action."""
        executed.append(step)
        return "done"

    def reopen(model: ScriptedModel) -> Server[RequestContext]:
        @input_guardrail(name="initial", run_in_parallel=False)
        async def initial(ctx, agent, data):
            started.append("initial")
            return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

        @input_guardrail(
            name="initial" if checks == "same_name" else "input",
            run_in_parallel=checks != "blocking",
        )
        async def check_input(ctx, agent, data):
            started.append("input")
            # Settle the parallel check only once the SDK asks to pause this tool.
            if checks != "blocking":
                await approval_requested.wait()
            if outcome == "cancel":
                raise asyncio.CancelledError
            if outcome == "exception":
                raise RuntimeError("private check failure")
            return GuardrailFunctionOutput(
                output_info=None, tripwire_triggered=outcome == "reject"
            )

        both = checks in {"agent_and_config", "same_name"}
        agent_checks = [initial] if both else [check_input]
        return Server(
            Agent(
                name="Recorder",
                tools=[record],
                model=model,
                input_guardrails=[] if checks == "none" else agent_checks,
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](database),
            delivery=delivery,
            run_config=RunConfig(
                tracing_disabled=True, input_guardrails=[check_input] if both else []
            ),
        )

    first = ScriptedModel([[function_call("record", {"step": "first"}, call_id="one")]])
    stream = await reopen(first).execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(stream, StreamingResult)
    expected = TurnState.WAITING if outcome == "pass" else TurnState.FAILED
    async with asyncio.timeout(10):
        events = await run(stream, expected)
    assert stream.thread_id and stream.turn_id
    thread, parent = stream.thread_id, stream.turn_id
    assert len(first.calls) == (0 if checks == "blocking" else 1)
    assert approval_requested.is_set() == (checks != "blocking")
    assert executed == []
    expected_checks = {
        "none": [],
        "agent": ["input"],
        "blocking": ["input"],
        "agent_and_config": ["initial", "input"],
        "same_name": ["initial", "input"],
    }[checks]
    assert started == expected_checks

    next_model = ScriptedModel([
        [function_call("record", {"step": "second"}, call_id="two")]
    ])
    restarted = reopen(next_model)
    assert await restarted.store.load_turn_state(thread, parent, OWNER) is expected
    if expected is TurnState.FAILED:
        (error,) = [e for e in events if isinstance(e, ErrorEvent)]
        assert not error.allow_retry
        with pytest.raises(ConflictError):
            await restarted.pending_reviews(
                thread, parent, OWNER, summarize=lambda call: call.agent_name
            )
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT 1 FROM approval_checkpoints").fetchone() is None
        assert not next_model.calls and executed == []
        return

    reviews = await restarted.pending_reviews(
        thread, parent, OWNER, summarize=lambda call: call.agent_name
    )
    (review,) = reviews
    assert reviews[review] == "Recorder"
    receipt = await restarted.approve(thread, parent, {review: True}, OWNER)
    assert receipt.state is TurnState.ACCEPTED and executed == []
    # Reopen after acceptance. The first action runs once, then the same
    # guarded run pauses again under a different review ID.
    resumed = reopen(next_model)
    second = await resumed.continue_approval(thread, receipt.turn_id, OWNER)
    await run(second, TurnState.WAITING)
    assert second.turn_id == receipt.turn_id
    assert executed == ["first"]
    with pytest.raises(ConflictError):
        await resumed.continue_approval(thread, receipt.turn_id, OWNER)

    final = reopen(ScriptedModel([[assistant_message("Recorded")]]))
    (next_review,) = await final.pending_reviews(
        thread, receipt.turn_id, OWNER, summarize=lambda call: call.agent_name
    )
    assert next_review != review
    await run(
        await final.resume_approval(thread, receipt.turn_id, {next_review: True}, OWNER)
    )
    assert executed == ["first", "second"]
    assert started == expected_checks


@pytest.mark.parametrize("location", ["agent", "override", "inherited"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_nested_stream_checks_the_child_policy(
    tmp_path: Path, location: str, cancel: bool
):
    requested = asyncio.Event()
    checked: list[str] = []
    executed: list[str] = []

    @input_guardrail
    async def check(ctx, agent, data):
        checked.append(agent.name)
        if agent.name == "Child":
            await requested.wait()
            if cancel:
                raise asyncio.CancelledError
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    async def ask(ctx, args, call_id) -> bool:
        requested.set()
        return True

    @function_tool(needs_approval=ask)
    async def record() -> str:
        """Record a synthetic action."""
        executed.append("record")
        return "done"

    async def consume(event):
        pass

    def reopen(resume: bool):
        child = Agent(
            name="Child",
            model=ScriptedModel([
                [assistant_message("Recorded")]
                if resume
                else [function_call("record", {}, call_id="inner")]
            ]),
            tools=[record],
            input_guardrails=[check] if location == "agent" else [],
        )
        tool = child.as_tool(
            tool_name="delegate",
            tool_description="Ask the child agent.",
            on_stream=consume,
            run_config=RunConfig(input_guardrails=[check], tracing_disabled=True)
            if location == "override"
            else None,
        )
        return Server(
            Agent(
                name="Parent",
                tools=[tool],
                model=ScriptedModel([
                    [assistant_message("Done")]
                    if resume
                    else [function_call("delegate", {"input": "go"}, call_id="outer")]
                ]),
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "nested.db"),
            run_config=RunConfig(
                tracing_disabled=True,
                input_guardrails=[check] if location == "inherited" else [],
            ),
        )

    first = await reopen(False).execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(first, StreamingResult)
    async with asyncio.timeout(10):
        await run(first, TurnState.FAILED if cancel else TurnState.WAITING)
    assert first.thread_id and first.turn_id and requested.is_set()
    assert executed == []
    assert sorted(checked) == (
        ["Child", "Parent"] if location == "inherited" else ["Child"]
    )
    resumed = reopen(True)
    if cancel:
        with pytest.raises(ConflictError):
            await resumed.pending_reviews(
                first.thread_id, first.turn_id, OWNER, summarize=lambda call: "unused"
            )
        return
    (review,) = await resumed.pending_reviews(
        first.thread_id, first.turn_id, OWNER, summarize=lambda call: call.agent_name
    )
    await run(
        await resumed.resume_approval(
            first.thread_id, first.turn_id, {review: True}, OWNER
        )
    )
    assert executed == ["record"]


async def test_handoff_checks_do_not_replace_the_starting_policy(tmp_path: Path):
    checked: list[str] = []

    @input_guardrail
    async def check(ctx, agent, data):
        checked.append(agent.name)
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @function_tool(needs_approval=True)
    async def record() -> str:
        """Return a synthetic value."""
        return "done"

    def reopen(resume: bool):
        target = Agent(
            name="Specialist",
            model=ScriptedModel([
                [assistant_message("Recorded")]
                if resume
                else [function_call("record", {}, call_id="action")]
            ]),
            tools=[record],
            input_guardrails=[check],
        )
        return Server(
            Agent(
                name="Router",
                model=ScriptedModel([
                    [function_call("transfer_to_specialist", {}, call_id="transfer")]
                ]),
                input_guardrails=[check],
                handoffs=[target],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "handoff.db"),
            run_config=RunConfig(
                tracing_disabled=True, run_handoff_input_guardrails=True
            ),
        )

    first = await reopen(False).execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(first, StreamingResult)
    await run(first, TurnState.WAITING)
    assert first.thread_id and first.turn_id
    resumed = reopen(True)
    (review,) = await resumed.pending_reviews(
        first.thread_id, first.turn_id, OWNER, summarize=lambda call: call.agent_name
    )
    await run(
        await resumed.resume_approval(
            first.thread_id, first.turn_id, {review: True}, OWNER
        )
    )
    assert checked == ["Router", "Specialist"]
