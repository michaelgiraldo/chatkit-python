"""Verify pending and accepted checkpoints before running any tool after a restart."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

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
from tests.test_native_history import OWNER, message, run
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


def replace_checkpoint(db: Path, accepted: bool, change: str) -> None:
    table = "approval_receipts" if accepted else "approval_checkpoints"
    with closing(sqlite3.connect(db)) as conn, conn:
        (raw,) = conn.execute(f"SELECT checkpoint FROM {table}").fetchone()
        record = json.loads(raw)
        if change.startswith("legacy_"):
            # Turnspan 16 stores only the SDK's serialized guardrail outcomes.
            record.pop("input_binding", None)
            state = json.loads(record["payload"])
            if change == "legacy_cancelled":
                state["input_guardrail_results"] = []
            elif change == "legacy_rejected":
                state["input_guardrail_results"][0]["output"]["tripwireTriggered"] = (
                    True
                )
            elif change == "legacy_unknown":
                del state["input_guardrail_results"][0]["output"]["tripwireTriggered"]
            elif change == "legacy_terminal":
                state["terminal_unrecoverable"] = True
            record["payload"] = json.dumps(state)
        if change == "damaged":
            record["payload"] = "{"
        if change == "different_payload":
            state = json.loads(record["payload"])
            state["input_guardrail_results"][0]["output"]["outputInfo"] = "changed"
            record["payload"] = json.dumps(state)
        conn.execute(f"UPDATE {table} SET checkpoint = ?", (json.dumps(record),))


@pytest.mark.parametrize("accepted", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        "legacy_cancelled",
        "legacy_passed",
        "legacy_unguarded",
        "legacy_rejected",
        "legacy_terminal",
        "legacy_unknown",
        "damaged",
        "different_payload",
        "renamed",
        "moved",
        "mode",
        "removed",
    ],
)
async def test_reverify_before_review_claim_and_continuation(
    tmp_path: Path, accepted: bool, change: str
):
    database = tmp_path / "restart.db"
    actions: list[str] = []
    checks: list[str] = []

    @function_tool(needs_approval=True)
    async def record() -> str:
        """Record the synthetic decision."""
        actions.append("done")
        return "done"

    def reopen(model: ScriptedModel, *, after: bool):
        @input_guardrail(
            name="renamed" if after and change == "renamed" else "check",
            run_in_parallel=not (after and change == "mode"),
        )
        async def guard(ctx, agent, data):
            checks.append("pass")
            return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

        enabled = change != "legacy_unguarded" and not (after and change == "removed")
        global_check = after and change == "moved"
        return Server(
            Agent(
                name="Example",
                model=model,
                tools=[record],
                input_guardrails=[guard] if enabled and not global_check else [],
            ),
            store=SQLiteThreadStore[RequestContext](database),
            run_config=RunConfig(
                tracing_disabled=True, input_guardrails=[guard] if global_check else []
            ),
        )

    server = reopen(
        ScriptedModel([[function_call("record", {}, call_id="one")]]), after=False
    )
    result = await server.execute(CreateThread(input=message("Record")), OWNER)
    assert isinstance(result, StreamingResult)
    await run(result, TurnState.WAITING)
    assert result.thread_id and result.turn_id
    thread, parent = result.thread_id, result.turn_id
    (review,) = await server.pending_reviews(
        thread, parent, OWNER, summarize=lambda c: "example"
    )
    decisions = {review: True}
    successor = None
    if accepted:
        successor = (await server.approve(thread, parent, decisions, OWNER)).turn_id
    replace_checkpoint(database, accepted, change)
    model = ScriptedModel([[assistant_message("Recorded")]])
    restarted = reopen(model, after=True)
    formatter = Mock(return_value="summary")
    if change in ("legacy_passed", "legacy_unguarded"):
        if not successor:
            assert await restarted.pending_reviews(
                thread, parent, OWNER, summarize=formatter
            ) == {review: "summary"}
            successor = (
                await restarted.approve(thread, parent, decisions, OWNER)
            ).turn_id
        await run(await restarted.continue_approval(thread, successor, OWNER))
        assert actions == ["done"]
    else:
        if successor:
            with pytest.raises(ApprovalError):
                await restarted.continue_approval(thread, successor, OWNER)
            assert (
                await restarted.store.load_turn_state(thread, successor, OWNER)
                is TurnState.ACCEPTED
            )
        else:
            with pytest.raises(ApprovalError):
                await restarted.pending_reviews(
                    thread, parent, OWNER, summarize=formatter
                )
            formatter.assert_not_called()
            with pytest.raises(ApprovalError):
                await restarted.approve(thread, parent, decisions, OWNER)
            assert (
                await restarted.store.load_turn_state(thread, parent, OWNER)
                is TurnState.WAITING
            )
        assert not model.calls and actions == []
    assert checks == ([] if change == "legacy_unguarded" else ["pass"])
