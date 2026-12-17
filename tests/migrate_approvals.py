"""Reopen guarded approvals written by the published Turnspan 16 wheel."""

import argparse
import asyncio
import json
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Literal
from unittest import TestCase
from unittest.mock import Mock

from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunConfig,
    function_tool,
    input_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call
from pydantic import TypeAdapter

from tests._types import RequestContext
from tests.migrate_sqlite import (
    REVIEWER,
    Approval,
    allow,
    consume,
    message,
    replay_approval,
)
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState

type Delivery = Literal["streaming", "reviewed_text"]


class GuardedApproval(Approval):
    cancelled: bool


def server(
    store: SQLiteThreadStore[RequestContext],
    model: ScriptedModel,
    executions: list[str],
    delivery: Delivery,
    *,
    cancel_check: bool = False,
    missing_tool: bool = False,
) -> Server[RequestContext]:
    requested = asyncio.Event()

    async def ask(ctx, args, call_id) -> bool:
        requested.set()
        return True

    @input_guardrail(name="validate", run_in_parallel=True)
    async def validate(ctx, agent, data):
        # Agents 0.27.0 could save a pause even when this check was cancelled.
        await requested.wait()
        if cancel_check:
            raise asyncio.CancelledError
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


async def write(
    store: SQLiteThreadStore[RequestContext],
    delivery: Delivery,
    accepted: bool,
    cancelled: bool,
) -> GuardedApproval:
    executions: list[str] = []
    model = ScriptedModel([[function_call("publish", {}, call_id="publish")]])
    app = server(store, model, executions, delivery, cancel_check=cancelled)
    stream = await app.execute(CreateThread(input=message("Publish")), REVIEWER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    await consume(stream, TurnState.WAITING)
    thread, turn = stream.thread_id, stream.turn_id
    checkpoint = await store.load_pending_checkpoint(thread, turn, REVIEWER)
    results = json.loads(checkpoint.payload)["input_guardrail_results"]
    assert len(results) == (0 if cancelled else 1)
    (review,) = checkpoint.pending_review_ids
    successor = None
    if accepted:
        receipt = await app.approve(thread, turn, {review: True}, REVIEWER)
        assert receipt.state is TurnState.ACCEPTED
        successor = receipt.turn_id
    assert not executions
    return GuardedApproval(
        thread=thread,
        turn=turn,
        review=review,
        successor=successor,
        delivery=delivery,
        cancelled=cancelled,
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


async def read(store: SQLiteThreadStore[RequestContext], item: GuardedApproval) -> None:
    thread, turn = item.thread, item.turn
    decisions = {item.review: True}
    executions: list[str] = []
    model = ScriptedModel([[assistant_message("Published")]])
    # A worker with the wrong tool set must leave valid work recoverable.
    # For a cancelled check, use the correct tool set to isolate the failure.
    delivery: Delivery = (
        "streaming" if item.delivery == "reviewed_text" else "reviewed_text"
    )
    blocked = server(
        store, model, executions, delivery, missing_tool=not item.cancelled
    )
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
    assert not model.calls and not executions
    if item.cancelled:
        return

    app = server(store, model, executions, delivery)
    await replay_approval(app, item)
    assert executions == ["published"]
    model.assert_complete()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["write", "read"])
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    path: Path = args.database
    ids = path.with_suffix(".json")
    adapter = TypeAdapter(list[GuardedApproval])
    cases: list[tuple[Delivery, bool, bool]] = [
        (delivery, accepted, cancelled)
        for delivery in ("streaming", "reviewed_text")
        for accepted in (False, True)
        for cancelled in (False, True)
    ]
    if args.phase == "write":
        assert version("openai-chatkit") == "1.6.6+turnspan.16"
        assert version("openai-agents") == "0.27.0"
        if path.exists() or ids.exists():
            parser.error("Use a new disposable database path.")
        store = SQLiteThreadStore[RequestContext](path)
        approvals = [await write(store, *case) for case in cases]
        ids.write_bytes(adapter.dump_json(approvals))
    else:
        approvals = adapter.validate_json(ids.read_bytes())
        assert [
            (i.delivery, i.successor is not None, i.cancelled) for i in approvals
        ] == cases
        store = SQLiteThreadStore[RequestContext](path)
        for item in approvals:
            await read(store, item)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=60))
