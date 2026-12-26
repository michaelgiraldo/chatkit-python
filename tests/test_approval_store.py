import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest

from tests._types import RequestContext
from turnspan.errors import (
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    TurnSupersededError,
)
from turnspan.execution import ExecutionAttempt
from turnspan.models import StructuredInputItem, ThreadMetadata
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ApprovalThreadStore
from turnspan.store_checks import check_approval_store
from turnspan.turns import ApprovalCheckpoint, TurnState

OWNER = RequestContext(user_id="example-owner")
CHECKPOINT = ApprovalCheckpoint(
    sdk_version="1.0.0",
    payload='{"input_guardrail_results": []}',
    pending_review_ids=("example-review",),
    review_binding="0" * 64,
    delivery="streaming",
)
DECISIONS = {"example-review": True}


async def start_turn[TContext](
    store: ApprovalThreadStore[TContext], context: TContext
) -> ThreadMetadata:
    thread = ThreadMetadata(id="example-thread", created_at=datetime.now(UTC))
    await store.begin_turn(thread.id, "original", context, create_thread=thread)
    await store.start_turn(thread.id, "original", context)
    return thread


@pytest.fixture
def approval_store(
    tmp_path: Path,
) -> tuple[ApprovalThreadStore[RequestContext], RequestContext]:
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
            thread.id,
            "original",
            {},
            context,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="next",
        )
    with pytest.raises(ConflictError, match="already reserved"):
        await store.claim_approval(
            thread.id,
            "original",
            DECISIONS,
            context,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="original",
        )
    assert (
        await store.load_pending_approval(thread.id, "original", context)
        == CHECKPOINT.pending_review_ids
    )

    await store.begin_turn(thread.id, "newer-message", context)
    with pytest.raises(ConflictError):
        await store.claim_approval(
            thread.id,
            "original",
            DECISIONS,
            context,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="next",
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
            thread.id,
            "original",
            DECISIONS,
            outsider,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="outside",
        )

    receipts = await asyncio.gather(
        first.claim_approval(
            thread.id,
            "original",
            DECISIONS,
            OWNER,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="first",
        ),
        second.claim_approval(
            thread.id,
            "original",
            DECISIONS,
            OWNER,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="second",
        ),
    )
    assert receipts[0] == receipts[1]
    receipt = receipts[0]
    assert (receipt.parent_turn_id, receipt.state) == ("original", TurnState.ACCEPTED)
    loser = "second" if receipt.turn_id == "first" else "first"
    with pytest.raises(NotFoundError):
        await initial.load_turn_state(thread.id, loser, OWNER)
    with pytest.raises(NotFoundError):
        await first.load_accepted_approval(thread.id, receipt.turn_id, outsider)
    with pytest.raises(ConflictError):
        await initial.load_pending_approval(thread.id, "original", OWNER)
    with pytest.raises(ConflictError, match="different decisions"):
        await second.claim_approval(
            thread.id,
            "original",
            {"example-review": False},
            OWNER,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="changed",
        )

    reopened = SQLiteThreadStore[RequestContext](path)
    executable = await reopened.load_accepted_approval(
        thread.id, receipt.turn_id, OWNER
    )
    assert executable.checkpoint == CHECKPOINT
    assert executable.decisions == DECISIONS
    starts = await asyncio.gather(
        first.start_turn(thread.id, receipt.turn_id, OWNER),
        second.start_turn(thread.id, receipt.turn_id, OWNER),
        return_exceptions=True,
    )
    assert starts.count(ExecutionAttempt("original", 1, receipt.turn_id)) == 1
    assert sum(isinstance(result, ConflictError) for result in starts) == 1
    replay = await reopened.claim_approval(
        thread.id,
        "original",
        DECISIONS,
        OWNER,
        expected_checkpoint=None,
        next_turn_id="ignored",
    )
    assert (replay.turn_id, replay.state) == (receipt.turn_id, TurnState.RUNNING)
    with pytest.raises(ConflictError, match="no longer accepted"):
        await reopened.load_accepted_approval(thread.id, replay.turn_id, OWNER)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT checkpoint FROM approval_receipts").fetchone() == (
            None,
        )


async def test_migrating_pre_package_store_preserves_a_pending_review(tmp_path: Path):
    path = tmp_path / "legacy.sqlite3"
    previous = SQLiteThreadStore[RequestContext](path)
    thread = await start_turn(previous, OWNER)
    await previous.pause_for_approval(thread.id, "original", CHECKPOINT, OWNER)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE approval_receipts")
        conn.execute("PRAGMA user_version = 0")

    migrated = SQLiteThreadStore[RequestContext](path)
    assert await migrated.load_thread(thread.id, OWNER) == thread
    assert (
        await migrated.load_pending_approval(thread.id, "original", OWNER)
        == CHECKPOINT.pending_review_ids
    )
    receipt = await migrated.claim_approval(
        thread.id,
        "original",
        DECISIONS,
        OWNER,
        expected_checkpoint=CHECKPOINT,
        next_turn_id="after-upgrade",
    )
    assert receipt.turn_id == "after-upgrade"
    assert (
        await migrated.load_accepted_approval(thread.id, receipt.turn_id, OWNER)
    ).checkpoint == CHECKPOINT

    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(
        ValueError, match="Unsupported Turnspan SQLite schema version 99"
    ):
        SQLiteThreadStore[RequestContext](path)


@pytest.mark.parametrize("starting", [False, True])
async def test_cancelled_approval_write_has_a_durable_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, starting: bool
):
    path = tmp_path / "interrupted-review.sqlite3"
    store = SQLiteThreadStore[RequestContext](path)
    thread = await start_turn(store, OWNER)
    await store.pause_for_approval(thread.id, "original", CHECKPOINT, OWNER)
    if starting:
        await store.claim_approval(
            thread.id,
            "original",
            DECISIONS,
            OWNER,
            expected_checkpoint=CHECKPOINT,
            next_turn_id="accepted",
        )

    loop = asyncio.get_running_loop()
    committed = asyncio.Event()
    release_worker = Event()
    name = "_start_turn" if starting else "_claim_approval"
    operation = getattr(store, name)

    def pause_after_commit(*args, **kwargs):
        result = operation(*args, **kwargs)
        loop.call_soon_threadsafe(committed.set)
        assert release_worker.wait(5)
        return result

    monkeypatch.setattr(store, name, pause_after_commit)
    if starting:
        task = asyncio.create_task(store.start_turn(thread.id, "accepted", OWNER))
    else:
        task = asyncio.create_task(
            store.claim_approval(
                thread.id,
                "original",
                DECISIONS,
                OWNER,
                expected_checkpoint=CHECKPOINT,
                next_turn_id="accepted",
            )
        )
    try:
        async with asyncio.timeout(2):
            await committed.wait()
            task.cancel()
    finally:
        release_worker.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    reopened = SQLiteThreadStore[RequestContext](path)
    receipt = await reopened.claim_approval(
        thread.id,
        "original",
        DECISIONS,
        OWNER,
        expected_checkpoint=None,
        next_turn_id="ignored",
    )
    assert receipt.turn_id == "accepted"
    if starting:
        assert receipt.state is TurnState.CANCELLED
        with pytest.raises(ConflictError):
            await reopened.load_accepted_approval(thread.id, receipt.turn_id, OWNER)
    else:
        assert receipt.state is TurnState.ACCEPTED
        assert (
            await reopened.load_accepted_approval(thread.id, receipt.turn_id, OWNER)
        ).checkpoint == CHECKPOINT


async def test_approval_store_contract_across_connections(tmp_path: Path):
    database = tmp_path / "approval-checks.db"
    store = SQLiteThreadStore[RequestContext](database)
    await check_approval_store(
        store,
        OWNER,
        other_context=RequestContext(user_id="other"),
        peer=SQLiteThreadStore(database),
        context_factory=lambda context: RequestContext(user_id=context.user_id),
    )
    assert not (await store.load_threads(10, None, "asc", OWNER)).data
