"""A replacement worker must be able to resolve outstanding local calls."""

from dataclasses import replace
from pathlib import Path
from typing import Literal
from unittest.mock import Mock

import pytest
from agents import (
    Agent,
    FunctionTool,
    RunConfig,
    Tool,
    function_tool,
    handoff,
    tool_namespace,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.diagnostics import Stage
from turnspan.errors import ApprovalError, ConflictError, NotFoundError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


async def pause(server: Server) -> tuple[str, str, str]:
    stream = await server.execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(stream, StreamingResult)
    await run(stream, TurnState.WAITING)
    assert stream.thread_id and stream.turn_id
    (review,) = await server.pending_reviews(
        stream.thread_id, stream.turn_id, OWNER, summarize=lambda _: "Record"
    )
    return stream.thread_id, stream.turn_id, review


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    "change", ["removed", "disabled", "duplicate", "namespace", "deferred"]
)
async def test_static_tool_drift_preserves_waiting_and_accepted_work(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"], change: str
):
    executed: list[str] = []
    reports = []

    @function_tool(needs_approval=True)
    async def record(value: str) -> str:
        executed.append(value)
        return "done"

    def scoped(scope: str) -> FunctionTool:
        return tool_namespace(name=scope, description="Example", tools=[record])[0]

    namespace = "original" if change == "namespace" else None
    tool = scoped(namespace) if namespace else record
    if change == "deferred":
        tool = replace(record, defer_loading=True)
        namespace = "record"

    def reopen(tools: list[FunctionTool], model: ScriptedModel):
        return Server(
            Agent(
                name="Example",
                model=model,
                tools=[*tools],
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "reviews.db"),
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
            on_diagnostic=reports.append,
        )

    model = ScriptedModel([
        [
            function_call(
                "record", {"value": "private value"}, call_id="one", namespace=namespace
            )
        ]
    ])
    thread, parent, review = await pause(reopen([tool], model))
    decisions = {review: True}
    changed = {
        "removed": [],
        "disabled": [replace(record, is_enabled=False)],
        "duplicate": [record, replace(record)],
        "namespace": [scoped("replacement"), record],
        "deferred": [record],
    }
    idle = ScriptedModel([])
    stale = reopen(changed[change], idle)
    formatter = Mock(return_value="unused")
    with pytest.raises(NotFoundError):
        await stale.pending_reviews(
            thread, parent, RequestContext(user_id="other"), summarize=formatter
        )
    with pytest.raises(ApprovalError):
        await stale.pending_reviews(thread, parent, OWNER, summarize=formatter)
    formatter.assert_not_called()
    with pytest.raises(ApprovalError):
        await stale.approve(thread, parent, decisions, OWNER)
    assert await stale.store.load_turn_state(thread, parent, OWNER) is TurnState.WAITING

    restored = reopen([tool], ScriptedModel([[assistant_message("Done")]]))
    receipt = await restored.approve(thread, parent, decisions, OWNER)
    assert receipt.state is TurnState.ACCEPTED
    assert await stale.approve(thread, parent, decisions, OWNER) == receipt
    with pytest.raises(ConflictError):
        await stale.approve(thread, parent, {review: False}, OWNER)
    with pytest.raises(ApprovalError):
        await stale.continue_approval(thread, receipt.turn_id, OWNER)
    assert (
        await stale.store.load_turn_state(thread, receipt.turn_id, OWNER)
        is TurnState.ACCEPTED
    )
    assert not idle.calls and executed == []
    assert [r.stage for r in reports] == [Stage.VERIFY_CHECKPOINT] * 3
    assert "private value" not in repr(reports)

    await run(await restored.continue_approval(thread, receipt.turn_id, OWNER))
    replay = await stale.approve(thread, parent, decisions, OWNER)
    assert replay.turn_id == receipt.turn_id and replay.state is TurnState.COMPLETED
    assert executed == ["private value"]


async def test_completed_sibling_can_be_retired_while_waiting(tmp_path: Path):
    effects = []

    @function_tool
    async def lookup() -> str:
        effects.append("lookup")
        return "done"

    @function_tool(needs_approval=True)
    async def record() -> str:
        effects.append("record")
        return "done"

    def reopen(first: bool):
        model = ScriptedModel([
            [
                function_call("lookup", {}, call_id="one"),
                function_call("record", {}, call_id="two"),
            ]
            if first
            else [assistant_message("Done")]
        ])
        return Server(
            Agent(
                name="Example",
                model=model,
                tools=[lookup, record] if first else [record],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "sibling.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, turn, review = await pause(reopen(True))
    assert effects == ["lookup"]
    await run(await reopen(False).resume_approval(thread, turn, {review: True}, OWNER))
    assert effects == ["lookup", "record"]


@pytest.mark.parametrize("route", ["handoff", "nested", "agent_tool"])
async def test_pending_call_belongs_to_the_original_agent(tmp_path: Path, route: str):
    @function_tool(needs_approval=True)
    async def record() -> str:
        return "done"

    def reopen(changed: bool):
        specialist = Agent(
            name="Replacement" if changed and route == "agent_tool" else "Specialist",
            model=ScriptedModel([[function_call("record", {}, call_id="inner")]]),
            tools=[] if changed else [record],
        )
        transfer = route == "handoff"
        call = (
            function_call("transfer_to_specialist", {}, call_id="transfer")
            if transfer
            else function_call("delegate", {"input": "go"}, call_id="outer")
        )
        router = Agent(
            name="Router",
            model=ScriptedModel([[call]]),
            tools=[record],
            handoffs=[handoff(specialist)] if transfer else [],
        )
        if not transfer:
            router.tools.append(
                specialist.as_tool(
                    tool_name="delegate",
                    tool_description="Ask.",
                    needs_approval=route == "agent_tool",
                )
            )
        return Server(
            router,
            store=SQLiteThreadStore[RequestContext](tmp_path / "routes.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, parent, review = await pause(reopen(False))
    with pytest.raises(ApprovalError):
        await reopen(True).approve(thread, parent, {review: True}, OWNER)


async def test_explicit_rejection_can_finish_without_the_removed_function(
    tmp_path: Path,
):
    @function_tool(needs_approval=True)
    async def record() -> str:
        pytest.fail("A rejected call must never execute.")

    def reopen(first: bool):
        return Server(
            Agent(
                name="Example",
                model=ScriptedModel([
                    [function_call("record", {}, call_id="one")]
                    if first
                    else [assistant_message("Skipped")]
                ]),
                tools=[record] if first else [],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "reject.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, parent, review = await pause(reopen(True))
    receipt = await reopen(False).approve(thread, parent, {review: False}, OWNER)
    await run(await reopen(False).continue_approval(thread, receipt.turn_id, OWNER))


@pytest.mark.parametrize("dynamic", [False, True])
async def test_preflight_does_not_invoke_dynamic_inventory_or_enablement(
    tmp_path: Path, dynamic: bool
):
    calls: list[str] = []

    def enabled(ctx, agent) -> bool:
        calls.append("enabled")
        return True

    @function_tool(needs_approval=True, is_enabled=enabled)
    async def record() -> str:
        calls.append("record")
        return "done"

    class DynamicAgent(Agent):
        async def get_all_tools(self, run_context) -> list[Tool]:
            calls.append("discover")
            return [record]

    def reopen(first: bool):
        agent_cls = DynamicAgent if dynamic else Agent
        return Server(
            agent_cls(
                name="Worker",
                tools=[] if dynamic else [record],
                model=ScriptedModel([
                    [function_call("record", {}, call_id="one")]
                    if first
                    else [assistant_message("Recorded")]
                ]),
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "dynamic.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, parent, review = await pause(reopen(True))
    calls.clear()
    receipt = await reopen(False).approve(thread, parent, {review: True}, OWNER)
    stream = await reopen(False).continue_approval(thread, receipt.turn_id, OWNER)
    assert not calls
    await run(stream)
    assert calls.count("record") == 1


async def test_tool_removed_between_open_and_first_read_preserves_receipt(
    tmp_path: Path,
):
    effects = []

    @function_tool(needs_approval=True)
    async def record() -> str:
        effects.append("record")
        return "recorded"

    model = ScriptedModel([
        [function_call("record", {}, call_id="one")],
        [assistant_message("Done")],
    ])
    agent = Agent(name="Worker", tools=[record], model=model)
    server = Server(
        agent,
        store=SQLiteThreadStore[RequestContext](tmp_path / "open.db"),
        run_config=RunConfig(tracing_disabled=True),
    )
    thread, parent, review = await pause(server)
    receipt = await server.approve(thread, parent, {review: True}, OWNER)
    async with await server.continue_approval(thread, receipt.turn_id, OWNER) as stream:
        agent.tools.clear()
        with pytest.raises(ApprovalError):
            await anext(stream)
    assert stream.final_state is TurnState.ACCEPTED
    assert effects == [] and len(model.calls) == 1
    agent.tools.append(record)
    await run(await server.continue_approval(thread, receipt.turn_id, OWNER))
    assert effects == ["record"]


async def test_mixed_decisions_require_an_intact_batch(tmp_path: Path):
    effects = []

    @function_tool(needs_approval=True)
    async def record() -> str:
        effects.append("record")
        return "ok"

    @function_tool(needs_approval=True)
    async def publish() -> str:
        effects.append("publish")
        return "ok"

    def reopen(*tools: FunctionTool):
        return Server(
            Agent(
                name="Worker",
                tools=[*tools],
                model=ScriptedModel([
                    [
                        function_call("record", {}, call_id="one"),
                        function_call("publish", {}, call_id="two"),
                    ],
                    [assistant_message("Done")],
                ]),
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "mixed.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    server = reopen(record, publish)
    stream = await server.execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(stream, StreamingResult)
    await run(stream, TurnState.WAITING)
    thread, parent = stream.thread_id, stream.turn_id
    assert thread and parent
    reviews = await server.pending_reviews(
        thread, parent, OWNER, summarize=lambda call: call.tool_name or "unknown"
    )
    assert set(reviews.values()) == {"record", "publish"}
    decisions = {review: name == "record" for review, name in reviews.items()}
    for tool in (record, publish):
        with pytest.raises(ApprovalError):
            await reopen(tool).approve(thread, parent, decisions, OWNER)
    assert effects == []
    assert (
        await server.store.load_turn_state(thread, parent, OWNER) is TurnState.WAITING
    )
    await run(await server.resume_approval(thread, parent, decisions, OWNER))
    assert effects == ["record"]
