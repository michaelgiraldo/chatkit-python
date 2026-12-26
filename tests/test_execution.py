"""Durable ownership of scoped work across independent server instances."""

from pathlib import Path

import pytest

from tests._types import RequestContext
from tests.helpers.storage_contract import make_thread, tool_invocation
from tests.test_approval_store import CHECKPOINT, OWNER
from turnspan.errors import ConflictError
from turnspan.models import ClientToolCallItem, StructuredInputItem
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
