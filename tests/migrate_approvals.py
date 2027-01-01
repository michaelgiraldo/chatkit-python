"""Reopen local and hosted approvals written by the previous release."""

import asyncio
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from unittest import TestCase
from unittest.mock import Mock

from agents import (
    Agent,
    GuardrailFunctionOutput,
    HostedMCPTool,
    RunConfig,
    function_tool,
    input_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call
from pydantic import TypeAdapter

from tests._types import RequestContext
from tests.helpers.provider import hosted_mcp_model
from tests.migrate_sqlite import (
    REVIEWER,
    Approval,
    allow,
    consume,
    message,
    migration_args,
    replay_approval,
)
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState

type Delivery = Literal["streaming", "reviewed_text"]


def server(
    store: SQLiteThreadStore[RequestContext],
    model: ScriptedModel,
    executions: list[str],
    delivery: Delivery,
    *,
    missing_tool: bool = False,
) -> Server[RequestContext]:
    requested = asyncio.Event()

    async def ask(ctx, args, call_id) -> bool:
        requested.set()
        return True

    @input_guardrail(name="validate", run_in_parallel=True)
    async def validate(ctx, agent, data):
        await requested.wait()
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @function_tool(needs_approval=ask)
    async def publish() -> str:
        executions.append("published")
        return "ok"

    return Server(
        Agent(
            name="Upgrade",
            model=model,
            tools=[] if missing_tool else [publish],
            input_guardrails=[validate],
            output_guardrails=[allow],
        ),
        store=store,
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )


def hosted_server(
    store: SQLiteThreadStore[RequestContext],
    model: ScriptedModel,
    delivery: Delivery,
    *,
    moved: bool = False,
) -> Server[RequestContext]:
    tool = HostedMCPTool(
        tool_config={
            "type": "mcp",
            "server_label": "example",
            "server_url": "https://example.com/moved"
            if moved
            else "https://example.com/mcp",
            "require_approval": "always",
        }
    )
    return Server(
        Agent(name="Upgrade", model=model, tools=[tool], output_guardrails=[allow]),
        store=store,
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )


async def write(
    store: SQLiteThreadStore[RequestContext],
    delivery: Delivery,
    accepted: bool,
    *,
    hosted: bool,
) -> Approval:
    executions: list[str] = []
    if hosted:
        app = hosted_server(store, hosted_mcp_model("example"), delivery)
    else:
        model = ScriptedModel([[function_call("publish", {}, call_id="publish")]])
        app = server(store, model, executions, delivery)
    stream = await app.execute(
        CreateThread(input=message("Look up" if hosted else "Publish")), REVIEWER
    )
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    await consume(stream, TurnState.WAITING)
    thread, turn = stream.thread_id, stream.turn_id
    checkpoint = await store.load_pending_checkpoint(thread, turn, REVIEWER)
    results = json.loads(checkpoint.payload)["input_guardrail_results"]
    assert len(results) == (0 if hosted else 1) and checkpoint.input_binding
    (review,) = checkpoint.pending_review_ids
    successor = None
    if accepted:
        receipt = await app.approve(thread, turn, {review: True}, REVIEWER)
        assert receipt.state is TurnState.ACCEPTED
        successor = receipt.turn_id
    assert not executions
    return Approval(
        thread=thread,
        turn=turn,
        review=review,
        successor=successor,
        delivery=delivery,
    )


@contextmanager
def blocked_review():
    """Check the expected diagnostic without printing failures in a passing CI run."""
    case = TestCase()
    with (
        case.assertLogs("turnspan", level="ERROR") as logged,
        case.assertRaises(ApprovalError),
    ):
        yield
    (record,) = logged.records
    assert vars(record)["turnspan_stage"] == "verify_checkpoint"


async def assert_blocked(blocked: Server[RequestContext], item: Approval) -> None:
    """A worker with the wrong tool set must leave work unclaimed."""
    store = blocked.store
    thread, turn = item.thread, item.turn
    decisions = {item.review: True}
    if item.successor is None:
        summary = Mock(return_value="unexpected")
        with blocked_review():
            await blocked.pending_reviews(thread, turn, REVIEWER, summarize=summary)
        summary.assert_not_called()
        with blocked_review():
            await blocked.approve(thread, turn, decisions, REVIEWER)
        assert await store.load_turn_state(thread, turn, REVIEWER) is TurnState.WAITING
    else:
        receipt = await blocked.approve(thread, turn, decisions, REVIEWER)
        assert receipt.turn_id == item.successor and receipt.state is TurnState.ACCEPTED
        with blocked_review():
            await blocked.continue_approval(thread, item.successor, REVIEWER)
        assert (
            await store.load_turn_state(thread, item.successor, REVIEWER)
            is TurnState.ACCEPTED
        )


async def read_hosted(
    store: SQLiteThreadStore[RequestContext], item: Approval, writer: str
) -> None:
    model = ScriptedModel([[assistant_message("Done")]])
    await assert_blocked(hosted_server(store, model, item.delivery, moved=True), item)
    assert not model.calls
    app = hosted_server(store, model, item.delivery)
    if int(writer.split(".")[0]) < 22:
        # The old checkpoint cannot prove the destination even on the original route.
        await assert_blocked(app, item)
        assert not model.calls
        return
    receipt = await app.approve(item.thread, item.turn, {item.review: True}, REVIEWER)
    assert item.successor is None or receipt.turn_id == item.successor
    await consume(await app.continue_approval(item.thread, receipt.turn_id, REVIEWER))
    (response,) = [
        entry
        for entry in model.calls[0].input
        if entry.get("type") == "mcp_approval_response"
    ]
    assert response["approval_request_id"] == "mcpr_0" and response["approve"] is True
    model.assert_complete()


async def read(store: SQLiteThreadStore[RequestContext], item: Approval) -> None:
    executions: list[str] = []
    model = ScriptedModel([[assistant_message("Published")]])
    delivery: Delivery = (
        "streaming" if item.delivery == "reviewed_text" else "reviewed_text"
    )
    await assert_blocked(
        server(store, model, executions, delivery, missing_tool=True), item
    )
    assert not model.calls and not executions

    app = server(store, model, executions, delivery)
    await replay_approval(app, item)
    assert executions == ["published"]
    model.assert_complete()


async def main() -> None:
    args = migration_args(__doc__)
    path: Path = args.database
    ids = path.with_suffix(".json")
    adapter = TypeAdapter(tuple[list[Approval], list[Approval]])
    cases: list[tuple[Delivery, bool]] = [
        (delivery, accepted)
        for delivery in ("streaming", "reviewed_text")
        for accepted in (False, True)
    ]
    if args.phase == "write":
        if path.exists() or ids.exists():
            raise FileExistsError("Use a new disposable database path.")
        store = SQLiteThreadStore[RequestContext](path)
        local = [await write(store, *case, hosted=False) for case in cases]
        hosted = [await write(store, *case, hosted=True) for case in cases]
        ids.write_bytes(adapter.dump_json((local, hosted)))
    else:
        local, hosted = adapter.validate_json(ids.read_bytes())
        for group in (local, hosted):
            assert [(i.delivery, i.successor is not None) for i in group] == cases
        store = SQLiteThreadStore[RequestContext](path)
        for item in local:
            await read(store, item)
        for item in hosted:
            await read_hosted(store, item, args.writer)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=60))
