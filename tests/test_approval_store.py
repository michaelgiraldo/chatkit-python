import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chatkit.errors import InvalidOperationError
from chatkit.models import StructuredInputItem, ThreadMetadata
from chatkit.store import (
    ApprovalThreadStore,
    ConflictError,
    NotFoundError,
    TurnSupersededError,
)
from chatkit.turns import ApprovalCheckpoint, TurnState
from docs.examples.in_memory_thread_store import InMemoryThreadStore
from docs.examples.sqlite_thread_store import SQLiteThreadStore
from tests._types import RequestContext

OWNER = RequestContext(user_id="example-owner")
CHECKPOINT = ApprovalCheckpoint(
    sdk_version="1.0.0",
    payload="opaque example",
    pending_call_ids=("example-call",),
    delivery="streaming",
)
DECISIONS = {"example-call": True}


async def start_turn[TContext](
    store: ApprovalThreadStore[TContext], context: TContext
) -> ThreadMetadata:
    thread = ThreadMetadata(id="example-thread", created_at=datetime.now(UTC))
    await store.begin_turn(thread.id, "original", context, create_thread=thread)
    await store.start_turn(thread.id, "original", context)
    return thread


@pytest.fixture(params=["memory", "sqlite"])
def approval_store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> tuple[ApprovalThreadStore, RequestContext | dict[str, object]]:
    if request.param == "memory":
        return InMemoryThreadStore(), {}
    return SQLiteThreadStore[RequestContext](tmp_path / "approvals.sqlite"), OWNER


async def test_invalid_or_stale_claim_does_not_consume_approval(approval_store):
    store, context = approval_store
    thread = await start_turn(store, context)
    with pytest.raises(ConflictError):
        await store.load_pending_approval(thread.id, "original", context)

    await store.pause_for_approval(thread.id, "original", CHECKPOINT, context)
    assert (
        await store.load_turn_state(thread.id, "original", context) is TurnState.WAITING
    )
    with pytest.raises(InvalidOperationError):
        await store.claim_approval(
            thread.id, "original", {}, context, next_turn_id="next"
        )
    with pytest.raises(ConflictError, match="already reserved"):
        await store.claim_approval(
            thread.id, "original", DECISIONS, context, next_turn_id="original"
        )
    assert (
        await store.load_pending_approval(thread.id, "original", context)
        == CHECKPOINT.pending_call_ids
    )

    await store.begin_turn(thread.id, "newer-message", context)
    with pytest.raises(ConflictError):
        await store.claim_approval(
            thread.id, "original", DECISIONS, context, next_turn_id="next"
        )
    with pytest.raises(TurnSupersededError):
        await store.pause_for_approval(thread.id, "original", CHECKPOINT, context)
    assert (
        await store.load_turn_state(thread.id, "original", context)
        is TurnState.SUPERSEDED
    )
    assert (
        await store.load_turn_state(thread.id, "newer-message", context)
        is TurnState.ACCEPTED
    )


async def test_cannot_pause_for_approval_while_waiting_for_a_form(approval_store):
    store, context = approval_store
    thread = await start_turn(store, context)
    form = StructuredInputItem(
        id="example-form", thread_id=thread.id, created_at=thread.created_at, inputs=[]
    )
    await store.add_thread_item(thread.id, form, context, turn_id="original")

    with pytest.raises(ConflictError, match="another pending input"):
        await store.pause_for_approval(thread.id, "original", CHECKPOINT, context)
    assert (
        await store.load_turn_state(thread.id, "original", context) is TurnState.RUNNING
    )
    with pytest.raises(ConflictError):
        await store.load_pending_approval(thread.id, "original", context)


async def test_sqlite_approval_allows_exactly_one_successor_across_connections(
    tmp_path: Path,
):
    path = tmp_path / "approvals.sqlite"
    initial = SQLiteThreadStore[RequestContext](path)
    thread = await start_turn(initial, OWNER)
    await initial.pause_for_approval(thread.id, "original", CHECKPOINT, OWNER)

    first = SQLiteThreadStore[RequestContext](path)
    second = SQLiteThreadStore[RequestContext](path)
    outsider = RequestContext(user_id="another-owner")
    with pytest.raises(NotFoundError):
        await first.load_pending_approval(thread.id, "original", outsider)
    with pytest.raises(NotFoundError):
        await first.claim_approval(
            thread.id, "original", DECISIONS, outsider, next_turn_id="outside"
        )

    async def claim(store: SQLiteThreadStore[RequestContext], successor: str) -> str:
        checkpoint = await store.claim_approval(
            thread.id, "original", DECISIONS, OWNER, next_turn_id=successor
        )
        assert checkpoint == CHECKPOINT
        return successor

    results = await asyncio.gather(
        claim(first, "first"), claim(second, "second"), return_exceptions=True
    )
    (winner,) = [result for result in results if isinstance(result, str)]
    (failure,) = [result for result in results if isinstance(result, BaseException)]
    assert isinstance(failure, ConflictError)
    assert await initial.load_turn_state(thread.id, winner, OWNER) is TurnState.ACCEPTED
    loser = "second" if winner == "first" else "first"
    with pytest.raises(NotFoundError):
        await initial.load_turn_state(thread.id, loser, OWNER)
    with pytest.raises(ConflictError):
        await initial.load_pending_approval(thread.id, "original", OWNER)
