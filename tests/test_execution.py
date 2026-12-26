"""Durable ownership of scoped work across independent server instances."""

from pathlib import Path

import pytest
from agents import Agent

from tests._types import RequestContext
from tests.helpers.storage_contract import make_thread, tool_invocation
from tests.test_approval_store import CHECKPOINT, OWNER
from turnspan.errors import ConflictError, NotFoundError
from turnspan.execution import NextStep, WaitReason
from turnspan.models import ClientToolCallItem, StructuredInputItem
from turnspan.server import Server
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState


@pytest.mark.parametrize("wait", ["approval", "client_tool", "form"])
async def test_old_form_cannot_displace_wait(tmp_path: Path, wait: str):
    path = tmp_path / "wait.db"
    store = SQLiteThreadStore[RequestContext](path)
    thread = make_thread()
    tid = thread.id
    old = StructuredInputItem(
        id="old", thread_id=tid, created_at=thread.created_at, inputs=[]
    )
    await store.begin_turn(tid, "first", OWNER, create_thread=thread)
    await store.start_turn(tid, "first", OWNER)
    await store.add_thread_item(tid, old, OWNER, turn_id="first")
    await store.finish_turn(tid, "first", TurnOutcome.COMPLETED, OWNER)
    await store.begin_turn(tid, "next", OWNER)
    await store.start_turn(tid, "next", OWNER)
    current = old.model_copy(update={"id": "new"})
    if wait == "approval":
        await store.pause_for_approval(tid, "next", CHECKPOINT, OWNER)
    else:
        if wait == "client_tool":
            tool = ClientToolCallItem(
                id="tool",
                thread_id=tid,
                created_at=thread.created_at,
                name="example",
                arguments={},
            )
            await store.register_client_tool_call(
                tid, tool, tool_invocation(tool, "next"), OWNER
            )
        else:
            await store.add_thread_item(tid, current, OWNER, turn_id="next")
        assert (
            await store.finish_turn(tid, "next", TurnOutcome.COMPLETED, OWNER)
            == TurnState.WAITING
        )

    peer = SQLiteThreadStore[RequestContext](path)
    waiting = await peer.execution_status(tid, "next", OWNER)
    assert waiting.wait is WaitReason(wait) and waiting.next_step is NextStep.ANSWER
    with pytest.raises(ConflictError):
        await peer.claim_pending_item(
            tid,
            old,
            old.model_copy(update={"status": "answered"}),
            OWNER,
            next_turn_id="stale",
        )
    assert await store.load_item(tid, old.id, OWNER) == old
    assert await store.load_turn_state(tid, "next", OWNER) is TurnState.WAITING
    if wait == "approval":
        assert await store.load_pending_checkpoint(tid, "next", OWNER) == CHECKPOINT
    elif wait == "client_tool":
        assert await store.load_client_tool_status(tid, "tool", OWNER) == "pending"
    else:
        assert (
            await peer.claim_pending_item(
                tid,
                current,
                current.model_copy(update={"status": "answered"}),
                OWNER,
                next_turn_id="reply",
            )
            == "reply"
        )
    if wait == "approval":
        await peer.claim_approval(
            tid,
            "next",
            {"example-review": True},
            OWNER,
            next_turn_id="reply",
            expected_checkpoint=CHECKPOINT,
        )
    elif wait == "client_tool":
        await peer.claim_client_tool(tid, "tool", {}, OWNER, next_turn_id="reply")
    prior = await store.execution_status(tid, "next", OWNER)
    current_status = await store.execution_status(tid, "reply", OWNER)
    assert (
        not prior.current and prior.wait is None and prior.next_step is NextStep.RELOAD
    )
    assert current_status.execution_id == prior.execution_id == "next"
    assert current_status.revision == 1 and current_status.next_step is NextStep.OPEN
    assert current_status.started_at is None


async def test_recover_only_a_current_lost_attempt(tmp_path: Path):
    path = tmp_path / "worker.db"
    store = SQLiteThreadStore[RequestContext](path)
    thread = make_thread()
    tid = thread.id
    await store.begin_turn(tid, "start", OWNER, create_thread=thread)
    await store.start_turn(tid, "start", OWNER)
    await store.pause_for_approval(tid, "start", CHECKPOINT, OWNER)
    await store.claim_approval(
        tid,
        "start",
        {"example-review": True},
        OWNER,
        next_turn_id="worker",
        expected_checkpoint=CHECKPOINT,
    )
    server = Server(Agent(name="test"), store=SQLiteThreadStore[RequestContext](path))
    with pytest.raises(ConflictError):
        await server.interrupt_execution(tid, "worker", OWNER)
    await store.start_turn(tid, "worker", OWNER)
    lost = await server.execution_status(tid, "worker", OWNER)
    assert lost.started_at is not None and lost.next_step is NextStep.OBSERVE
    other = RequestContext(user_id="other")
    with pytest.raises(NotFoundError):
        await server.execution_status(tid, "worker", other)
    with pytest.raises(ConflictError):
        await server.interrupt_execution(tid, "worker", other)
    with pytest.raises(ConflictError):
        await server.interrupt_execution(tid, "start", OWNER)
    failed = await server.interrupt_execution(tid, "worker", OWNER)
    assert failed.state is TurnState.FAILED and failed.next_step is NextStep.VERIFY
    with pytest.raises(ConflictError):
        await store.require_running_turn(tid, "worker", OWNER)
    with pytest.raises(ConflictError):
        await server.interrupt_execution(tid, "worker", OWNER)
    assert (
        await store.finish_turn(tid, "worker", TurnOutcome.COMPLETED, OWNER)
        is TurnState.FAILED
    )
    replay = await store.claim_approval(
        tid,
        "start",
        {"example-review": True},
        OWNER,
        next_turn_id="duplicate",
        expected_checkpoint=None,
    )
    assert replay.turn_id == "worker" and replay.state is TurnState.FAILED
    await store.delete_thread(tid, OWNER)
    with pytest.raises(NotFoundError):
        await server.execution_status(tid, "worker", OWNER)


async def test_attempt_diagnostics_follow_approval_across_restart(
    tmp_path: Path, caplog
):
    from agents import RunConfig
    from agents.testing import ModelStep, ScriptedModel, function_call

    from tests.test_approval_handoffs import pause, record
    from tests.test_native_history import OWNER as reviewer
    from tests.test_native_history import run

    outcomes = []
    reports = []

    def reopen(step):
        return Server(
            Agent(name="Example", model=ScriptedModel([step]), tools=[record]),
            store=SQLiteThreadStore[RequestContext](tmp_path / "attempts.db"),
            run_config=RunConfig(tracing_disabled=True),
            on_diagnostic=reports.append,
            on_request_finished=outcomes.append,
        )

    thread, parent = await pause(reopen([function_call("record", {}, call_id="test")]))
    first = outcomes[-1]
    assert (first.execution_id, first.turn_id, first.revision) == (parent, parent, 0)
    worker = reopen(ModelStep(error=TimeoutError("sensitive")))
    (review,) = await worker.pending_reviews(
        thread, parent, reviewer, summarize=lambda c: "Record"
    )
    stream = await worker.resume_approval(thread, parent, {review: True}, reviewer)
    await run(stream, TurnState.FAILED)
    assert stream.turn_id and stream.turn_id != parent
    (failure,) = reports
    assert f"execution_id={parent} revision=1" in caplog.text
    assert "sensitive" not in caplog.text
    for event in (failure, outcomes[-1]):
        assert event.request_id != first.request_id
        assert (event.execution_id, event.turn_id, event.revision) == (
            parent,
            stream.turn_id,
            1,
        )
        assert "sensitive" not in str(event.to_dict())
