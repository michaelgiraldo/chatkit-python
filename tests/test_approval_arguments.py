"""A reviewed default must survive a restart without entering public records."""

import json
from pathlib import Path
from typing import Annotated, Literal
from unittest.mock import Mock

import pytest
from agents import (
    Agent,
    FunctionTool,
    Handoff,
    ModelSettings,
    RunConfig,
    function_tool,
    tool_namespace,
)
from agents.models import get_default_model_settings
from agents.testing import ScriptedModel, assistant_message, function_call
from openai.types.shared import Reasoning
from pydantic import BeforeValidator, Field, StringConstraints

from tests._types import RequestContext
from tests.test_approval_handoffs import pause
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.diagnostics import Stage
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import ToolReview, TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_preview_uses_python_names_defaults_and_conversions(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    effects = []

    @function_tool(needs_approval=True, strict_mode=False)
    async def label(
        labels: Annotated[
            list[Annotated[str, StringConstraints(to_lower=True)]], Field(alias="tags")
        ],
        group: str = "private-default",
    ) -> str:
        effects.append((labels, group))
        return "ok"

    def reopen(model: ScriptedModel):
        return Server(
            Agent(
                name="Example",
                model=model,
                output_guardrails=[allow_text],
                tools=[
                    *tool_namespace(name="items", description="Items", tools=[label])
                ],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "preview.db"),
            run_config=RunConfig(tracing_disabled=True),
            delivery=delivery,
        )

    first = reopen(
        ScriptedModel([
            [
                function_call(
                    "label", {"tags": ["ALPHA"]}, namespace="items", call_id="one"
                )
            ]
        ])
    )
    result = await first.execute(CreateThread(input=message("Apply")), OWNER)
    assert isinstance(result, StreamingResult) and result.thread_id and result.turn_id
    events = await run(result, TurnState.WAITING)
    assert "private-default" not in str(events)
    thread, turn = result.thread_id, result.turn_id
    checkpoint = await SQLiteThreadStore[RequestContext](
        tmp_path / "preview.db"
    ).load_pending_checkpoint(thread, turn, OWNER)
    assert "private-default" not in checkpoint.model_dump_json()
    observed: list[ToolReview] = []

    def describe(call: ToolReview) -> str:
        observed.append(call)
        return "Apply label"

    server = reopen(ScriptedModel([[assistant_message("Done")]]))
    summaries = await server.pending_reviews(thread, turn, OWNER, summarize=describe)
    (review,) = summaries
    (call,) = observed
    assert call.arguments and json.loads(call.arguments) == {"tags": ["ALPHA"]}
    assert call.effective_arguments is not None
    assert call.effective_arguments == {"labels": ["alpha"], "group": "private-default"}
    assert "private-default" not in repr(call)
    call.effective_arguments["labels"].append("changed")
    assert (
        await server.pending_reviews(thread, turn, OWNER, summarize=describe)
        == summaries
    )
    assert observed[-1].effective_arguments == {
        "labels": ["alpha"],
        "group": "private-default",
    }
    assert not effects
    await run(await server.resume_approval(thread, turn, {review: True}, OWNER))
    assert effects == [(["alpha"], "private-default")]


@pytest.mark.parametrize("change", ["default", "unavailable"])
async def test_changed_defaults_block_before_claim_and_first_read(
    tmp_path: Path, change: str
):
    effects = []
    reports = []

    def configured(value: str, *, dynamic: bool = False) -> FunctionTool:
        @function_tool(
            needs_approval=True,
            strict_mode=False,
            is_enabled=(lambda ctx, agent: True) if dynamic else True,
        )
        async def select(group: str = value) -> str:
            effects.append(group)
            return "ok"

        return select

    original = configured("private-original")
    changed = configured("private-changed", dynamic=change == "unavailable")

    def worker(tool: FunctionTool, model: ScriptedModel):
        agent = Agent(name="Example", tools=[tool], model=model)
        return agent, Server(
            agent,
            store=SQLiteThreadStore[RequestContext](tmp_path / "change.db"),
            run_config=RunConfig(tracing_disabled=True),
            on_diagnostic=reports.append,
        )

    _, first = worker(
        original, ScriptedModel([[function_call("select", {}, call_id="one")]])
    )
    thread, parent = await pause(first)
    (review,) = await first.pending_reviews(
        thread, parent, OWNER, summarize=lambda _: "Select"
    )
    decisions = {review: True}
    model = ScriptedModel([[assistant_message("Done")]])
    _, stale = worker(changed, model)
    formatter = Mock(return_value="unused")
    with pytest.raises(ApprovalError):
        await stale.pending_reviews(thread, parent, OWNER, summarize=formatter)
    formatter.assert_not_called()
    with pytest.raises(ApprovalError):
        await stale.approve(thread, parent, decisions, OWNER)
    assert await stale.store.load_turn_state(thread, parent, OWNER) is TurnState.WAITING
    agent, healthy = worker(original, model)
    receipt = await healthy.approve(thread, parent, decisions, OWNER)
    with pytest.raises(ApprovalError):
        await stale.continue_approval(thread, receipt.turn_id, OWNER)
    async with await healthy.continue_approval(
        thread, receipt.turn_id, OWNER
    ) as stream:
        agent.tools[:] = [changed]
        with pytest.raises(ApprovalError):
            await anext(stream)
    assert stream.final_state is TurnState.ACCEPTED
    assert {report.stage for report in reports} == {Stage.VERIFY_CHECKPOINT}
    assert "private-" not in repr(reports) and not effects and not model.calls
    agent.tools[:] = [original]
    await run(await healthy.continue_approval(thread, receipt.turn_id, OWNER))
    assert effects == ["private-original"]


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_review_binds_dictionary_iteration_order_across_restart(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    effects = []

    def worker(default: dict[str, int], *, first=False):
        @function_tool(needs_approval=True, strict_mode=False)
        async def select(options: dict[str, int] = default) -> str:
            effects.append(next(iter(options)))
            return "ok"

        model = ScriptedModel(
            [[function_call("select", {}, call_id="one")]]
            if first
            else [[assistant_message("Done")]]
        )
        return Server(
            Agent(
                name="Example",
                tools=[select],
                model=model,
                output_guardrails=[allow_text],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "order.db"),
            run_config=RunConfig(tracing_disabled=True),
            delivery=delivery,
        )

    def describe(call: ToolReview) -> str:
        assert call.effective_arguments is not None
        return next(iter(call.effective_arguments["options"]))

    original = {"left": 1, "right": 2}
    server = worker(original, first=True)
    thread, turn = await pause(server)
    reviews = await server.pending_reviews(thread, turn, OWNER, summarize=describe)
    (review,) = reviews
    assert reviews[review] == "left"
    decisions = {review: True}
    reordered = worker({"right": 2, "left": 1})
    with pytest.raises(ApprovalError):
        await reordered.pending_reviews(thread, turn, OWNER, summarize=describe)
    with pytest.raises(ApprovalError):
        await reordered.approve(thread, turn, decisions, OWNER)
    await run(await worker(original).resume_approval(thread, turn, decisions, OWNER))
    assert effects == ["left"]


async def test_unknown_preview_never_runs_application_validators(tmp_path: Path):
    seen = []

    def inspect(value):
        seen.append(value)
        return value

    @function_tool(needs_approval=True)
    async def select(group: Annotated[str, BeforeValidator(inspect)]) -> str:
        return group

    @function_tool(needs_approval=True)
    async def ping() -> str:
        return "pong"

    model = ScriptedModel([
        [
            function_call("select", {"group": "private-input"}, call_id="one"),
            function_call("ping", {}, call_id="two"),
        ],
        [assistant_message("Done")],
    ])
    app = Server(
        Agent(name="Example", tools=[select, ping], model=model),
        store=SQLiteThreadStore[RequestContext](tmp_path / "validator.db"),
        run_config=RunConfig(tracing_disabled=True),
    )
    thread, turn = await pause(app)
    previews = {}

    def describe(call: ToolReview) -> str:
        previews[call.tool_name] = call.effective_arguments
        return call.tool_name or "unknown"

    reviews = await app.pending_reviews(thread, turn, OWNER, summarize=describe)
    assert previews == {"select": None, "ping": {}}
    assert not seen
    await run(
        await app.resume_approval(
            thread, turn, {key: name == "ping" for key, name in reviews.items()}, OWNER
        )
    )
    assert not seen


@pytest.mark.parametrize("nested", [False, True])
async def test_declared_handoff_rechecks_effective_values_without_rerouting(
    tmp_path: Path, nested: bool
):
    effects = []
    path = tmp_path / "owner.db"

    def reopen(*, first=False, changed=False, missing=False, duplicate=False):
        @function_tool(needs_approval=True, strict_mode=False)
        async def select(
            group: str = "changed" if changed else "private-default",
        ) -> str:
            effects.append(group)
            return "ok"

        specialist = Agent(
            name="Specialist",
            tools=[select],
            model=ScriptedModel(
                [[function_call("select", {}, call_id="inner")]]
                if first
                else [[assistant_message("Done")]]
            ),
        )
        other = Agent(name="Specialist" if duplicate else "Other", tools=[select])

        async def route(ctx, args):
            effects.append("route")
            return specialist

        targets = [other] if missing else [other, specialist]
        if first:
            targets.reverse()
        router = Agent(
            name="Router",
            tools=[select],
            model=ScriptedModel([[function_call("route", {}, call_id="transfer")]]),
            handoffs=[
                Handoff(
                    tool_name="route",
                    tool_description="Choose.",
                    agent_name="Router",
                    input_json_schema={"type": "object", "properties": {}},
                    target_agents=targets,
                    on_invoke_handoff=route,
                )
            ],
        )
        root = (
            Agent(
                name="Root",
                tools=[router.as_tool(tool_name="delegate", tool_description="Ask.")],
                model=ScriptedModel(
                    [[function_call("delegate", {"input": "Check"}, call_id="outer")]]
                    if first
                    else [[assistant_message("Done")]]
                ),
            )
            if nested
            else router
        )
        return Server(
            root,
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(
                tracing_disabled=True, run_handoff_input_guardrails=True
            ),
        )

    thread, turn = await pause(reopen(first=True))
    checkpoint = await SQLiteThreadStore[RequestContext](path).load_pending_checkpoint(
        thread, turn, OWNER
    )
    assert "private-default" not in checkpoint.model_dump_json()
    (review,) = checkpoint.pending_review_ids
    for stale in (reopen(changed=True), reopen(missing=True), reopen(duplicate=True)):
        with pytest.raises(ApprovalError):
            await stale.approve(thread, turn, {review: True}, OWNER)
    observed = []

    def describe(call: ToolReview) -> str:
        observed.append((call.agent_name, call.effective_arguments))
        return "Select group"

    restored = reopen()
    await restored.pending_reviews(thread, turn, OWNER, summarize=describe)
    assert observed == [("Specialist", {"group": "private-default"})]
    assert effects == ["route"]
    await run(await restored.resume_approval(thread, turn, {review: True}, OWNER))
    assert effects == ["route", "private-default"]


@pytest.mark.parametrize("selected", ["left", "right"])
@pytest.mark.parametrize("change_defaults", [False, True])
async def test_same_name_agent_tools_keep_their_approval_owner_after_reordering(
    tmp_path: Path,
    selected: str,
    change_defaults: bool,
    monkeypatch: pytest.MonkeyPatch,
):
    effects = []

    def desk(name: str):
        @function_tool(needs_approval=True, strict_mode=False)
        async def record(group: str = name) -> str:
            effects.append((name, group))
            return "ok"

        settings = (
            get_default_model_settings()
            if name == "left"
            else ModelSettings(reasoning=Reasoning(effort="low"), verbosity="low")
        )
        return Agent(
            name="Desk",
            tools=[record],
            model_settings=settings.to_json_dict() if change_defaults else settings,
        ).as_tool(tool_name=name, tool_description="Record.")

    def reopen(first: bool):
        tools = [desk("left"), desk("right")]
        if not first:
            tools.reverse()
        model = ScriptedModel(
            [
                [function_call(selected, {"input": "Check"}, call_id="outer")],
                [function_call("record", {}, call_id="inner")],
            ]
            if first
            else [[assistant_message("Recorded")], [assistant_message("Done")]]
        )
        return Server(
            Agent(name="Root", tools=[*tools]),
            store=SQLiteThreadStore[RequestContext](tmp_path / "same.db"),
            run_config=RunConfig(tracing_disabled=True, model=model),
        )

    if change_defaults:
        monkeypatch.setenv("OPENAI_DEFAULT_MODEL", "gpt-5.6-luna")
    thread, turn = await pause(reopen(True))
    if change_defaults:
        monkeypatch.delenv("OPENAI_DEFAULT_MODEL")
    server = reopen(False)

    def describe(call: ToolReview) -> str:
        assert call.effective_arguments is not None
        return call.effective_arguments["group"]

    reviews = await server.pending_reviews(thread, turn, OWNER, summarize=describe)
    (review,) = reviews
    assert reviews[review] == selected
    await run(await server.resume_approval(thread, turn, {review: True}, OWNER))
    assert effects == [(selected, selected)]
