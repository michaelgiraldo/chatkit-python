"""A hosted approval decision must reach the server that requested it."""

import json
from pathlib import Path
from typing import Literal
from unittest.mock import Mock

import pytest
from agents import Agent, HostedMCPTool, RunConfig, function_tool
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.helpers.provider import hosted_mcp_model
from tests.test_approval_handoffs import pause
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan._approval_inputs import ApprovalInputs
from turnspan.diagnostics import Stage
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import ToolReview, TurnState


def hosted(
    label: str = "private-label",
    *,
    server_url: str | None = None,
    tunnel_id: str | None = None,
    connector_id: Literal["connector_dropbox"] | None = None,
) -> HostedMCPTool:
    tool = HostedMCPTool(
        tool_config={
            "type": "mcp",
            "server_label": label,
            "require_approval": "always",
        }
    )
    if server_url is not None:
        tool.tool_config["server_url"] = server_url
    if tunnel_id is not None:
        tool.tool_config["tunnel_id"] = tunnel_id
    if connector_id is not None:
        tool.tool_config["connector_id"] = connector_id
    if server_url is None and tunnel_id is None and connector_id is None:
        tool.tool_config["server_url"] = "https://example.com/private-server"
    return tool


def worker(
    path: Path,
    tools: list[HostedMCPTool],
    model: ScriptedModel,
    delivery: Literal["streaming", "reviewed_text"] = "streaming",
    *,
    reports=None,
):
    return Server(
        Agent(
            name="Example", model=model, tools=[*tools], output_guardrails=[allow_text]
        ),
        store=SQLiteThreadStore[RequestContext](path),
        run_config=RunConfig(tracing_disabled=True),
        delivery=delivery,
        on_diagnostic=reports.append if reports is not None else None,
    )


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("decision", [False, True])
async def test_hosted_approval_survives_server_drift(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"], decision: bool
):
    path = tmp_path / "approval.db"
    first = worker(path, [hosted()], hosted_mcp_model("private-label"), delivery)
    thread, parent = await pause(first)
    (review,) = await first.pending_reviews(
        thread, parent, OWNER, summarize=lambda _: "Check"
    )
    decisions = {review: decision}
    idle = ScriptedModel([])
    reports = []
    formatter = Mock(return_value="unused")
    changed = [
        [],
        [hosted("renamed")],
        [hosted(), hosted()],
        [hosted(server_url="https://example.com/other")],
        [hosted(tunnel_id="synthetic-tunnel")],
        [hosted(connector_id="connector_dropbox")],
        [hosted(server_url="")],
        [hosted(server_url="https://example.com/private-server", tunnel_id="other")],
    ]
    for tools in changed:
        stale = worker(path, tools, idle, delivery, reports=reports)
        with pytest.raises(ApprovalError):
            await stale.pending_reviews(thread, parent, OWNER, summarize=formatter)
        with pytest.raises(ApprovalError):
            await stale.approve(thread, parent, decisions, OWNER)
    formatter.assert_not_called()
    assert await first.store.load_turn_state(thread, parent, OWNER) is TurnState.WAITING

    model = ScriptedModel([[assistant_message("Done")]])
    tool = hosted()
    tool.tool_config["authorization"] = "synthetic-replacement"
    restored = worker(path, [tool], model, delivery)
    receipt = await restored.approve(thread, parent, decisions, OWNER)
    for tools in changed:
        stale = worker(path, tools, idle, delivery, reports=reports)
        with pytest.raises(ApprovalError):
            await stale.continue_approval(thread, receipt.turn_id, OWNER)
    assert len(reports) == 3 * len(changed)
    assert {r.stage for r in reports} == {Stage.VERIFY_CHECKPOINT}
    assert "private-" not in repr(reports)
    assert not idle.calls

    async with await restored.continue_approval(
        thread, receipt.turn_id, OWNER
    ) as stream:
        tool.tool_config["server_url"] = "https://example.com/moved"
        with pytest.raises(ApprovalError):
            await anext(stream)
    assert stream.final_state is TurnState.ACCEPTED
    assert not model.calls
    tool.tool_config["server_url"] = "https://example.com/private-server"
    await run(await restored.continue_approval(thread, receipt.turn_id, OWNER))
    (response,) = [
        item
        for item in model.calls[0].input
        if item.get("type") == "mcp_approval_response"
    ]
    assert (
        response["approval_request_id"] == "mcpr_0" and response["approve"] is decision
    )


async def test_same_tool_names_have_private_server_labels(tmp_path: Path):
    path = tmp_path / "labels.db"
    left = hosted("private-left", tunnel_id="private-tunnel")
    right = hosted("private-right", connector_id="connector_dropbox")
    right.tool_config["authorization"] = "synthetic-secret"
    first = worker(
        path, [left, right], hosted_mcp_model("private-left", "private-right")
    )
    stream = await first.execute(CreateThread(input=message("Check")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    events = await run(stream, TurnState.WAITING)
    assert "private-" not in str(events)
    thread, turn = stream.thread_id, stream.turn_id
    checkpoint = await SQLiteThreadStore[RequestContext](path).load_pending_checkpoint(
        thread, turn, OWNER
    )
    assert all(
        value not in checkpoint.payload
        for value in ("private-tunnel", "connector_dropbox", "synthetic-secret")
    )

    def describe(call: ToolReview):
        assert call.tool_name == "lookup" and call.tool_namespace is None
        assert "private-" not in repr(call)
        return {"private-left": "Left", "private-right": "Right"}[
            call.mcp_server_label or ""
        ]

    model = ScriptedModel([[assistant_message("Done")]])
    server = worker(path, [right, left], model)
    reviews = await server.pending_reviews(thread, turn, OWNER, summarize=describe)
    assert set(reviews.values()) == {"Left", "Right"}
    decisions = {key: label == "Left" for key, label in reviews.items()}
    await run(await server.resume_approval(thread, turn, decisions, OWNER))
    assert {
        item["approval_request_id"]: item["approve"]
        for item in model.calls[0].input
        if item.get("type") == "mcp_approval_response"
    } == {"mcpr_0": True, "mcpr_1": False}


@pytest.mark.parametrize("nested", [True, False])
async def test_hosted_request_belongs_to_calling_agent(tmp_path: Path, nested: bool):
    def reopen(*, available: bool, initial: bool):
        specialist = Agent(
            name="Specialist",
            model=hosted_mcp_model("private-label")
            if initial
            else ScriptedModel([[assistant_message("Result")]]),
            tools=[hosted()] if available else [],
        )
        call = (
            function_call("delegate", {"input": "check"}, call_id="task")
            if nested
            else function_call("transfer_to_specialist", {}, call_id="task")
        )
        router = Agent(
            name="Router",
            tools=[hosted()],
            model=ScriptedModel([[call], [assistant_message("Done")]]),
        )
        if nested:
            router.tools.append(
                specialist.as_tool(tool_name="delegate", tool_description="Check.")
            )
        else:
            router.handoffs.append(specialist)
        return Server(
            router,
            store=SQLiteThreadStore[RequestContext](tmp_path / "child.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, parent = await pause(reopen(available=True, initial=True))
    stale = reopen(available=False, initial=False)
    with pytest.raises(ApprovalError):
        await stale.pending_reviews(thread, parent, OWNER, summarize=lambda _: "unused")
    server = reopen(available=True, initial=False)
    reviews = await server.pending_reviews(
        thread, parent, OWNER, summarize=lambda c: c.agent_name
    )
    assert list(reviews.values()) == ["Specialist"]
    await run(
        await server.resume_approval(
            thread, parent, {key: True for key in reviews}, OWNER
        )
    )


@pytest.mark.parametrize(
    "change", ["agent", "label", "name", "missing", "duplicate", "blank"]
)
async def test_inconsistent_hosted_origin_cannot_be_bound(tmp_path: Path, change: str):
    path = tmp_path / "origin.db"
    thread, turn = await pause(
        worker(path, [hosted()], hosted_mcp_model("private-label"))
    )
    checkpoint = await SQLiteThreadStore[RequestContext](path).load_pending_checkpoint(
        thread, turn, OWNER
    )
    state = json.loads(checkpoint.payload)
    (item,) = state["current_step"]["data"]["interruptions"]
    requests = state["last_processed_response"]["mcp_approval_requests"]
    match change:
        case "agent":
            item["agent"]["name"] = "private-other"
        case "label":
            requests[0]["mcp_tool"]["server_label"] = "private-other"
        case "name":
            item["tool_name"] = "private-other"
        case "missing":
            requests.clear()
        case "duplicate":
            requests.append(requests[0])
        case "blank":
            item["raw_item"]["server_label"] = " "
    inputs = ApprovalInputs.capture(Agent(name="Example", tools=[hosted()]), None)
    with pytest.raises(ApprovalError, match="pending hosted MCP request") as error:
        inputs.binding(checkpoint.model_copy(update={"payload": json.dumps(state)}))
    assert "private-" not in str(error.value)


async def test_deferred_hosted_callback_requires_original_route_and_mode(
    tmp_path: Path,
):
    path = tmp_path / "deferred.db"
    callback = Mock(return_value={"approve": True})
    auto = hosted("auto")
    auto.on_approval_request = callback
    manual = hosted("manual")
    first = worker(path, [auto, manual], hosted_mcp_model("auto", "manual"))
    thread, turn = await pause(first)
    (review,) = await first.pending_reviews(
        thread, turn, OWNER, summarize=lambda _: "Manual"
    )
    decisions = {review: False}
    moved = hosted("auto", server_url="https://example.com/moved")
    moved.on_approval_request = callback
    switched = hosted("manual")
    switched.on_approval_request = callback
    model = ScriptedModel([[assistant_message("Done")]])
    for registrations in (
        [manual],
        [manual, moved],
        [manual, hosted("auto")],
        [auto, switched],
    ):
        with pytest.raises(ApprovalError):
            await worker(path, registrations, model).approve(
                thread, turn, decisions, OWNER
            )
    callback.assert_not_called()
    restored = worker(path, [manual, auto], model)
    await run(await restored.resume_approval(thread, turn, decisions, OWNER))
    callback.assert_called_once()
    assert {
        item["approval_request_id"]: item["approve"]
        for item in model.calls[0].input
        if item.get("type") == "mcp_approval_response"
    } == {"mcpr_0": True, "mcpr_1": False}


async def test_completed_hosted_callback_can_be_retired(tmp_path: Path):
    @function_tool(needs_approval=True)
    async def publish() -> str:
        return "ok"

    callback = Mock(return_value={"approve": True})
    auto = hosted("auto")
    auto.on_approval_request = callback
    model = hosted_mcp_model("auto")
    model.enqueue([function_call("publish", {}, call_id="publish")])

    def reopen(initial: bool):
        return Server(
            Agent(
                name="Example",
                model=model
                if initial
                else ScriptedModel([[assistant_message("Done")]]),
                tools=[auto, publish] if initial else [publish],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "completed.db"),
            run_config=RunConfig(tracing_disabled=True),
        )

    thread, turn = await pause(reopen(True))
    callback.assert_called_once()
    restored = reopen(False)
    (review,) = await restored.pending_reviews(
        thread, turn, OWNER, summarize=lambda _: "Publish"
    )
    await run(await restored.resume_approval(thread, turn, {review: True}, OWNER))
    callback.assert_called_once()
