"""Approval recovery follows the policy of the run that paused."""

from pathlib import Path

import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    InputGuardrail,
    RunConfig,
    function_tool,
    handoff,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_native_history import OWNER, message, run
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@function_tool(needs_approval=True)
async def record() -> str:
    """Record a synthetic value."""
    return "recorded"


async def validate(ctx, agent, data):
    return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)


async def pause(server: Server) -> tuple[str, str]:
    first = await server.execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(first, StreamingResult)
    await run(first, TurnState.WAITING)
    assert first.thread_id and first.turn_id
    return first.thread_id, first.turn_id


@pytest.mark.parametrize(
    ("before", "after", "route"),
    [
        ("original", "original", "direct"),
        (None, "added", "direct"),
        ("original", "renamed", "direct"),
        ("original", None, "direct"),
        ("original", "original", "nested"),
        ("original", "original", "filtered"),
        ("original", "changed", "filtered"),
    ],
)
async def test_approval_requires_active_handoff_policy(
    tmp_path: Path, before: str | None, after: str | None, route: str
):
    def reopen(name: str | None, *, resume: bool):
        model = ScriptedModel([
            [assistant_message("Recorded")]
            if resume
            else [function_call("record", {}, call_id="action")]
        ])
        tool = record
        if route == "nested":
            tool = Agent(name="Child", model=model, tools=[record]).as_tool(
                tool_name="delegate", tool_description="Ask the child."
            )
            model = ScriptedModel([
                [assistant_message("Done")]
                if resume
                else [function_call("delegate", {"input": "go"}, call_id="outer")]
            ])
        specialist = Agent(
            name="Specialist",
            tools=[tool],
            model=model,
            input_guardrails=[InputGuardrail(validate, name=name)] if name else [],
        )
        target = specialist
        if route == "nested":
            target = handoff(specialist)
        elif route == "filtered":
            target = handoff(
                specialist, input_filter=lambda data: data.clone(new_items=())
            )
        return Server(
            Agent(
                name="Router",
                handoffs=[target],
                model=ScriptedModel([
                    [function_call("transfer_to_specialist", {}, call_id="transfer")]
                ]),
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "handoff.db"),
            run_config=RunConfig(
                tracing_disabled=True, run_handoff_input_guardrails=True
            ),
        )

    thread, turn = await pause(reopen(before, resume=False))
    server = reopen(after, resume=True)
    pending = server.pending_reviews(
        thread, turn, OWNER, summarize=lambda c: c.agent_name
    )
    if before != after:
        with pytest.raises(ApprovalError):
            await pending
        return
    reviews = await pending
    (review,) = reviews
    assert reviews[review] == ("Child" if route == "nested" else "Specialist")
    await run(await server.resume_approval(thread, turn, {review: True}, OWNER))


@pytest.mark.parametrize("name", [None, "named"])
async def test_guardrail_without_explicit_name_survives_second_pause(
    tmp_path: Path, name: str | None
):
    def reopen(call_id: str):
        return Server(
            Agent(
                name="Example",
                model=ScriptedModel([[function_call("record", {}, call_id=call_id)]]),
                tools=[record],
                input_guardrails=[InputGuardrail(validate, name=name)],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "twice.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, turn = await pause(reopen("first"))
    server = reopen("second")
    (review,) = await server.pending_reviews(
        thread, turn, OWNER, summarize=lambda c: c.agent_name
    )
    second = await server.resume_approval(thread, turn, {review: True}, OWNER)
    await run(second, TurnState.WAITING)
    assert second.turn_id
    (next_review,) = await reopen("third").pending_reviews(
        thread, second.turn_id, OWNER, summarize=lambda c: c.agent_name
    )
    assert next_review != review


@pytest.mark.parametrize("approve", [True, False])
async def test_resumed_handoff_filters_the_entire_interrupted_turn(
    tmp_path: Path, approve: bool
):
    """An earlier lookup in the paused batch must not reach the delegate."""
    seen = []
    delegate = ScriptedModel([[assistant_message("Received")]])

    @function_tool
    async def lookup() -> str:
        seen.append("lookup")
        return "internal detail"

    def reopen():
        return Server(
            Agent(
                name="Router",
                model=ScriptedModel([
                    [
                        function_call("lookup", {}, call_id="lookup"),
                        function_call("record", {}, call_id="record"),
                        function_call("transfer_to_specialist", {}, call_id="transfer"),
                    ]
                ]),
                tools=[lookup, record],
                handoffs=[
                    handoff(
                        Agent(name="Specialist", model=delegate),
                        input_filter=lambda data: data.clone(input_items=()),
                    )
                ],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "filtered.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, turn = await pause(reopen())
    assert seen == ["lookup"]
    server = reopen()
    (review,) = await server.pending_reviews(
        thread, turn, OWNER, summarize=lambda _: "Record"
    )
    await run(await server.resume_approval(thread, turn, {review: approve}, OWNER))
    assert seen == ["lookup"]
    (call,) = delegate.calls
    assert "Record" in str(call.input)
    assert "internal detail" not in str(call.input)


@pytest.mark.parametrize("guardrails", [False, True])
async def test_ambiguous_handoff_cannot_leave_an_unreadable_approval(
    tmp_path: Path, guardrails: bool
):
    """The SDK can route by tool name but a reviewer must identify one owner."""
    model = ScriptedModel([
        [function_call("select_left", {}, call_id="route")],
        [function_call("record", {}, call_id="action")],
    ])
    server = Server(
        Agent(
            name="Root",
            handoffs=[
                handoff(Agent(name="Desk", tools=[record]), tool_name_override=name)
                for name in ("select_left", "select_right")
            ],
        ),
        store=SQLiteThreadStore[RequestContext](tmp_path / "ambiguous.db"),
        run_config=RunConfig(
            model=model, tracing_disabled=True, run_handoff_input_guardrails=guardrails
        ),
    )
    result = await server.execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(result, StreamingResult)
    events = await run(result, TurnState.FAILED)
    assert events[-1].type == "error"
    assert result.thread_id and result.turn_id
    assert (
        await server.store.load_turn_state(result.thread_id, result.turn_id, OWNER)
        == TurnState.FAILED
    )
    assert len(model.calls) == 2
