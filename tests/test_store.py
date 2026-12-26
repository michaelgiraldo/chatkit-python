import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event, get_ident
from unittest.mock import Mock
from uuid import uuid4

import pytest
from anyio import CancelScope

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore, seed_thread
from tests.helpers.storage_contract import (
    ALTERNATIVE_CONTEXT,
    DEFAULT_CONTEXT,
    AttachmentRecordStoreContract,
    ThreadStoreContract,
    make_thread,
    tool_invocation,
)
from turnspan.errors import (
    ConflictError,
    NotFoundError,
    TurnSupersededError,
    UnsupportedOperationError,
)
from turnspan.models import (
    AssistantMessageItem,
    ClientToolCallItem,
    InferenceOptions,
    StructuredInputItem,
    ThreadMetadata,
    UserMessageItem,
)
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ThreadStore
from turnspan.store_checks import check_client_tool_store, check_thread_store
from turnspan.turns import ClientToolContinuation, TurnOutcome, TurnState


class TestSqliteStore(ThreadStoreContract, AttachmentRecordStoreContract):
    def setup_method(self, method):
        db_path = f"file:{method.__name__}?mode=memory&cache=shared"
        # Keep the shared in-memory database from being deleted when the last connection is closed
        self.db = sqlite3.connect(db_path, uri=True)
        store = SQLiteStore(db_path)
        self.store = store
        self.attachment_records = store

    def teardown_method(self, method):
        self.db.close()

    @pytest.mark.asyncio
    async def test_default_id_generators_use_default_prefixes(self):
        ctx = DEFAULT_CONTEXT
        thread_id = self.store.generate_thread_id(ctx)
        assert thread_id.startswith("thr_")
        assert len(thread_id.removeprefix("thr_")) == 32

        thread = make_thread(thread_id=thread_id)
        assert self.store.generate_item_id("message", thread, ctx).startswith("msg_")
        assert self.store.generate_item_id("tool_call", thread, ctx).startswith("tc_")
        assert self.store.generate_item_id("task", thread, ctx).startswith("tsk_")
        assert self.store.generate_item_id("workflow", thread, ctx).startswith("wf_")


class TestSqliteStoreCustomIds(ThreadStoreContract, AttachmentRecordStoreContract):
    def setup_method(self, method):
        db_path = f"file:{method.__name__}_custom?mode=memory&cache=shared"
        # Keep the shared in-memory database from being deleted when the last connection is closed
        self.db = sqlite3.connect(db_path, uri=True)

        class CustomSQLiteStore(SQLiteStore):
            def __init__(self, path: str):
                super().__init__(path)
                self.counter = 0

            def generate_thread_id(self, context) -> str:
                self.counter += 1
                return f"thr_custom_{self.counter}"

            def generate_item_id(
                self, item_type: str, thread: ThreadMetadata, context
            ) -> str:
                self.counter += 1
                return f"{item_type}_custom_{self.counter}_{thread.id}"

        store = CustomSQLiteStore(db_path)
        self.store = store
        self.attachment_records = store

    def teardown_method(self, method):
        self.db.close()

    @pytest.mark.asyncio
    async def test_overridden_id_generators_are_used(self):
        ctx = DEFAULT_CONTEXT
        thread_id = self.store.generate_thread_id(ctx)
        assert thread_id == "thr_custom_1"

        thread = make_thread(thread_id=thread_id)
        msg_id = self.store.generate_item_id("message", thread, ctx)
        tool_call_id = self.store.generate_item_id("tool_call", thread, ctx)
        task_id = self.store.generate_item_id("task", thread, ctx)

        assert msg_id == "message_custom_2_thr_custom_1"
        assert tool_call_id == "tool_call_custom_3_thr_custom_1"
        assert task_id == "task_custom_4_thr_custom_1"

        thread2 = make_thread(thread_id=self.store.generate_thread_id(ctx))
        assert thread2.id == "thr_custom_5"
        msg_id2 = self.store.generate_item_id("message", thread2, ctx)
        tool_call_id2 = self.store.generate_item_id("tool_call", thread2, ctx)
        task_id2 = self.store.generate_item_id("task", thread2, ctx)

        assert msg_id2 == "message_custom_6_thr_custom_5"
        assert tool_call_id2 == "tool_call_custom_7_thr_custom_5"
        assert task_id2 == "task_custom_8_thr_custom_5"


@pytest.mark.asyncio
async def test_sqlite_claim_and_patch_across_independent_connections(tmp_path: Path):
    db_path = str(tmp_path / "concurrent.sqlite")
    first_store, second_store = SQLiteStore(db_path), SQLiteStore(db_path)
    thread = make_thread()
    ctx = DEFAULT_CONTEXT
    await seed_thread(first_store, thread, ctx)
    pending = StructuredInputItem(
        id="form", thread_id=thread.id, created_at=thread.created_at, inputs=[]
    )
    await first_store.add_thread_item(thread.id, pending, ctx)

    barrier = Barrier(2, timeout=5)

    def claim_and_patch(store: SQLiteStore, value: str) -> bool:
        async def update() -> bool:
            replacement = pending.model_copy(update={"status": value})
            try:
                await store.claim_pending_item(thread.id, pending, replacement, ctx)
            except ConflictError:
                claimed = False
            else:
                claimed = True
            await store.patch_thread(thread.id, {"metadata_set": {value: True}}, ctx)
            return claimed

        barrier.wait()
        return asyncio.run(update())

    answered, skipped = await asyncio.gather(
        asyncio.to_thread(claim_and_patch, first_store, "answered"),
        asyncio.to_thread(claim_and_patch, second_store, "skipped"),
    )
    assert answered != skipped
    item = await first_store.load_item(thread.id, pending.id, ctx)
    assert isinstance(item, StructuredInputItem)
    assert item.status == ("answered" if answered else "skipped")
    patched = await first_store.load_thread(thread.id, ctx)
    assert patched.metadata == {"test": "test", "answered": True, "skipped": True}


@pytest.mark.parametrize("cancellation", ["asyncio", "anyio"])
async def test_sqlite_lock_wait_keeps_loop_responsive_and_settles_cancelled_turn(
    tmp_path: Path, cancellation: str
):
    path = tmp_path / "blocked.sqlite3"
    loop = asyncio.get_running_loop()
    loop_thread = get_ident()
    worker_started = asyncio.Event()
    scope_started = asyncio.Event()

    class ObservedStore(SQLiteThreadStore[RequestContext]):
        def _create_connection(self) -> sqlite3.Connection:
            conn = super()._create_connection()
            if get_ident() != loop_thread:
                loop.call_soon_threadsafe(worker_started.set)
            return conn

    peer = SQLiteThreadStore[RequestContext](path)
    store = ObservedStore(path)
    thread = make_thread()
    scope = CancelScope()

    async def accept() -> None:
        with scope:
            scope_started.set()
            await store.begin_turn(
                thread.id, "accepted", DEFAULT_CONTEXT, create_thread=thread
            )
            pytest.fail("A cancelled request returned successfully")

    with closing(sqlite3.connect(path)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        task = asyncio.create_task(accept())
        try:
            async with asyncio.timeout(2):
                await scope_started.wait()
                await worker_started.wait()
                if cancellation == "anyio":
                    scope.cancel()
                else:
                    task.cancel()
                await asyncio.sleep(0)
                if cancellation == "asyncio":
                    task.cancel()
                assert not task.done()
        finally:
            blocker.rollback()

    async with asyncio.timeout(2):
        if cancellation == "anyio":
            await task
            assert scope.cancelled_caught
        else:
            with pytest.raises(asyncio.CancelledError):
                await task
    assert (
        await peer.load_turn_state(thread.id, "accepted", DEFAULT_CONTEXT)
        is TurnState.ABANDONED
    )


@pytest.mark.parametrize("supersede", [False, True])
async def test_cancelled_sqlite_claim_preserves_committed_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, supersede: bool
):
    path = tmp_path / "cancelled-claim.sqlite3"
    store = SQLiteThreadStore[RequestContext](path)
    peer = SQLiteThreadStore[RequestContext](path)
    thread = make_thread()
    pending = ClientToolCallItem(
        id="pending",
        thread_id=thread.id,
        created_at=thread.created_at,
        name="example",
        arguments={},
    )
    completed = pending.model_copy(update={"status": "completed", "output": "hello"})
    await peer.begin_turn(thread.id, "parent", DEFAULT_CONTEXT, create_thread=thread)
    await peer.start_turn(thread.id, "parent", DEFAULT_CONTEXT)
    await peer.register_client_tool_call(
        thread.id, pending, tool_invocation(pending, "parent"), DEFAULT_CONTEXT
    )

    committed = asyncio.Event()
    release_worker = Event()
    loop = asyncio.get_running_loop()
    claim = store._claim_client_tool

    def pause_after_commit(*args, **kwargs):
        result = claim(*args, **kwargs)
        loop.call_soon_threadsafe(committed.set)
        assert release_worker.wait(5)
        return result

    monkeypatch.setattr(store, "_claim_client_tool", pause_after_commit)
    task = asyncio.create_task(
        store.claim_client_tool(
            thread.id, pending.id, "hello", DEFAULT_CONTEXT, next_turn_id="claimed"
        )
    )
    try:
        async with asyncio.timeout(2):
            await committed.wait()
            task.cancel()
            if supersede:
                await peer.begin_turn(thread.id, "newer", DEFAULT_CONTEXT)
    finally:
        release_worker.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await peer.load_item(thread.id, pending.id, DEFAULT_CONTEXT) == completed
    invocation = await peer.load_client_tool_invocation(
        thread.id, pending.id, DEFAULT_CONTEXT
    )
    assert invocation.continuation_turn_id == "claimed"
    expected = TurnState.SUPERSEDED if supersede else TurnState.ACCEPTED
    assert await peer.load_turn_state(thread.id, "claimed", DEFAULT_CONTEXT) is expected
    if supersede:
        await peer.require_current_turn(thread.id, "newer", DEFAULT_CONTEXT)


@pytest.mark.asyncio
async def test_callback_replay_compares_scoped_json_results(tmp_path: Path):
    thread = make_thread()
    path = tmp_path / "receipt.sqlite"
    store = SQLiteThreadStore[RequestContext](path)
    await store.begin_turn(thread.id, "parent", DEFAULT_CONTEXT, create_thread=thread)
    await store.start_turn(thread.id, "parent", DEFAULT_CONTEXT)
    pending = ClientToolCallItem(
        id="tool",
        thread_id=thread.id,
        created_at=thread.created_at,
        name="choose",
        arguments={},
    )
    await store.register_client_tool_call(
        thread.id, pending, tool_invocation(pending, "parent"), DEFAULT_CONTEXT
    )
    other = SQLiteThreadStore[RequestContext](path)

    async def submit(payload, context=DEFAULT_CONTEXT):
        return await other.claim_client_tool(
            thread.id, "tool", payload, context, next_turn_id=str(uuid4())
        )

    left, right = await asyncio.gather(
        submit({"x": [0, False], "y": "a"}), submit({"y": "a", "x": [0, False]})
    )
    assert left == right and left[2].continuation_turn_id is not None
    with pytest.raises(ConflictError):
        await submit({"x": [False, 0], "y": "a"})
    with pytest.raises(NotFoundError):
        await submit({"x": [0, False], "y": "a"}, ALTERNATIVE_CONTEXT)


@pytest.mark.parametrize("path", [":memory:", Path(":memory:"), ""])
def test_sqlite_rejects_per_connection_databases(path: str | Path):
    with pytest.raises(ValueError, match="database file"):
        SQLiteThreadStore[RequestContext](path)


async def test_core_store_check_requires_admitted_messages(tmp_path: Path):
    class MissingMessageStore(SQLiteThreadStore[RequestContext]):
        async def begin_turn(self, *args, **kwargs):
            kwargs.pop("message", None)
            await super().begin_turn(*args, **kwargs)

    with pytest.raises(AssertionError, match="begin_turn"):
        await check_thread_store(
            MissingMessageStore(tmp_path / "messages.db"),
            DEFAULT_CONTEXT,
            other_context=ALTERNATIVE_CONTEXT,
            check_structured_input=False,
            check_retry=False,
        )


@pytest.mark.parametrize(
    "operation",
    ["require_current_turn", "require_running_turn", "patch_thread", "start_turn"],
)
async def test_core_store_check_requires_precise_ownership_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
):
    store = SQLiteThreadStore[RequestContext](tmp_path / "ownership.db")
    original = getattr(store, operation)

    async def general_conflict(*args, **kwargs):
        try:
            return await original(*args, **kwargs)
        except TurnSupersededError as exc:
            raise ConflictError("No longer current") from exc

    monkeypatch.setattr(store, operation, general_conflict)
    with pytest.raises(AssertionError, match="TurnSupersededError"):
        await check_thread_store(
            store, DEFAULT_CONTEXT, other_context=ALTERNATIVE_CONTEXT
        )


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("missing_id", "successor"),
        ("new_id_on_replay", "replay"),
        ("changed_answer", "different answer"),
        ("ignored_submission", "different submission"),
    ],
)
async def test_core_store_check_requires_replayable_form_claims(
    tmp_path: Path, fault: str, reason: str
):
    class BrokenFormStore(SQLiteThreadStore[RequestContext]):
        async def claim_pending_item(
            self,
            thread_id,
            expected,
            replacement,
            context,
            *,
            next_turn_id=None,
            submission=None,
        ):
            if (
                fault == "changed_answer"
                and expected.status == "answered"
                and expected != replacement
            ):
                return next_turn_id
            successor = await super().claim_pending_item(
                thread_id,
                expected,
                replacement,
                context,
                next_turn_id=next_turn_id,
                submission=None if fault == "ignored_submission" else submission,
            )
            if fault == "missing_id":
                return None
            if fault == "new_id_on_replay":
                return next_turn_id
            return successor

    path = tmp_path / "forms.db"
    with pytest.raises(AssertionError, match=reason):
        await check_thread_store(
            BrokenFormStore(path),
            DEFAULT_CONTEXT,
            other_context=ALTERNATIVE_CONTEXT,
            peer=BrokenFormStore(path),
        )


@pytest.mark.asyncio
async def test_app_store_checks_work_with_independent_instances(tmp_path: Path):
    path = tmp_path / "contract.sqlite3"
    store = SQLiteThreadStore[RequestContext](path)
    peer = SQLiteThreadStore[RequestContext](path)
    await check_thread_store(
        store, DEFAULT_CONTEXT, other_context=ALTERNATIVE_CONTEXT, peer=peer
    )
    await check_client_tool_store(
        store, DEFAULT_CONTEXT, other_context=ALTERNATIVE_CONTEXT, peer=peer
    )


@pytest.mark.parametrize("check", [check_thread_store, check_client_tool_store])
@pytest.mark.parametrize(
    "independent_peer", [False, True], ids=["single-store", "peer-store"]
)
async def test_store_checks_isolate_requests_from_the_same_visitor(
    tmp_path: Path, check, independent_peer: bool
):
    class Context(RequestContext):
        turn_id: str | None = None

    visitor = Context(user_id="visitor")
    other = Context(user_id="another-visitor")
    factory_visitors: set[str] = set()
    claims: list[Context] = []

    def new_request(template: Context) -> Context:
        factory_visitors.add(template.user_id)
        return Context(user_id=template.user_id)

    class RequestAwareStore(SQLiteThreadStore[Context]):
        async def start_turn(self, thread_id, turn_id, context):
            attempt = await super().start_turn(thread_id, turn_id, context)
            context.turn_id = turn_id
            return attempt

        async def register_client_tool_call(self, thread_id, item, invocation, context):
            assert context.turn_id == invocation.turn_id, (
                "Tool registration lost its turn"
            )
            await super().register_client_tool_call(
                thread_id, item, invocation, context
            )

        async def bind_claim(self, context, next_turn_id):
            assert context.turn_id is None, (
                "Submission inherited another request's turn"
            )
            claims.append(context)
            context.turn_id = next_turn_id
            await asyncio.sleep(0)  # Let the competing request bind its own turn.
            assert context.turn_id == next_turn_id

        async def claim_pending_item(
            self,
            thread_id,
            expected,
            replacement,
            context,
            *,
            next_turn_id=None,
            submission=None,
        ):
            await self.bind_claim(context, next_turn_id)
            return await super().claim_pending_item(
                thread_id,
                expected,
                replacement,
                context,
                next_turn_id=next_turn_id,
                submission=submission,
            )

        async def claim_client_tool(
            self, thread_id, item_id, output, context, *, next_turn_id
        ):
            await self.bind_claim(context, next_turn_id)
            return await super().claim_client_tool(
                thread_id, item_id, output, context, next_turn_id=next_turn_id
            )

    path = tmp_path / "requests.sqlite3"
    await check(
        RequestAwareStore(path),
        visitor,
        other_context=other,
        peer=RequestAwareStore(path) if independent_peer else None,
        context_factory=new_request,
    )

    first, second = claims[-2:]
    assert first is not second
    assert first.user_id == second.user_id == visitor.user_id
    assert first.turn_id != second.turn_id
    assert visitor.turn_id is None
    assert factory_visitors == {visitor.user_id, other.user_id}


async def test_core_store_check_works_without_browser_tools(tmp_path: Path):
    path = tmp_path / "text.sqlite3"
    store = Mock(spec=ThreadStore, wraps=SQLiteThreadStore[RequestContext](path))
    peer = Mock(spec=ThreadStore, wraps=SQLiteThreadStore[RequestContext](path))
    await check_thread_store(
        store, DEFAULT_CONTEXT, other_context=ALTERNATIVE_CONTEXT, peer=peer
    )
    with pytest.raises(UnsupportedOperationError):
        await check_client_tool_store(
            store, DEFAULT_CONTEXT, other_context=ALTERNATIVE_CONTEXT, peer=peer
        )
    assert not (await peer.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data


@pytest.mark.parametrize("supports_retry", [False, True])
async def test_core_store_check_skips_unsupported_operations(
    tmp_path: Path, supports_retry: bool
):
    class TextStore(SQLiteThreadStore[RequestContext]):
        claim_pending_item = ThreadStore.claim_pending_item
        if not supports_retry:
            load_retry_target = ThreadStore.load_retry_target
            begin_retry = ThreadStore.begin_retry
        delete_thread = ThreadStore.delete_thread

    path = tmp_path / "text-operations.sqlite3"
    store = TextStore(path)
    peer = TextStore(path)
    await check_thread_store(
        store,
        DEFAULT_CONTEXT,
        other_context=ALTERNATIVE_CONTEXT,
        peer=peer,
        check_structured_input=False,
        check_retry=supports_retry,
        check_thread_deletion=False,
    )

    (thread,) = (await peer.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data
    items = await peer.load_thread_items(thread.id, None, 10, "asc", DEFAULT_CONTEXT)
    assert len(items.data) == (1 if supports_retry else 6)


async def test_client_tool_store_check_works_without_retry_or_thread_deletion(
    tmp_path: Path,
):
    class CallbackStore(SQLiteThreadStore[RequestContext]):
        load_retry_target = ThreadStore.load_retry_target
        begin_retry = ThreadStore.begin_retry
        delete_thread = ThreadStore.delete_thread

    path = tmp_path / "callback-operations.sqlite3"
    await check_client_tool_store(
        CallbackStore(path),
        DEFAULT_CONTEXT,
        other_context=ALTERNATIVE_CONTEXT,
        peer=CallbackStore(path),
        check_retry=False,
        check_thread_deletion=False,
    )


async def test_core_store_check_verifies_thread_deletion(tmp_path: Path):
    class RetainingStore(SQLiteThreadStore[RequestContext]):
        async def delete_thread(self, thread_id: str, context: RequestContext) -> None:
            pass

    path = tmp_path / "retained-thread.sqlite3"
    with pytest.raises(AssertionError, match="A deleted thread must be unavailable"):
        await check_thread_store(
            RetainingStore(path),
            DEFAULT_CONTEXT,
            other_context=ALTERNATIVE_CONTEXT,
            peer=RetainingStore(path),
        )


@pytest.mark.parametrize("broken_order", ["asc", "desc"])
async def test_core_store_check_detects_repeated_visible_page(
    tmp_path: Path, broken_order: str
):
    class RepeatingPageStore(SQLiteThreadStore[RequestContext]):
        async def load_thread_items(
            self, thread_id, after, limit, order, context, *, include_hidden=True
        ):
            if not include_hidden and order == broken_order:
                after = None
            return await super().load_thread_items(
                thread_id, after, limit, order, context, include_hidden=include_hidden
            )

    store = RepeatingPageStore(tmp_path / "repeated-page.sqlite3")
    with pytest.raises(
        AssertionError, match=f"browser-visible {broken_order} history at page 2"
    ):
        await check_thread_store(
            store, DEFAULT_CONTEXT, other_context=ALTERNATIVE_CONTEXT
        )
    assert not (await store.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data


@pytest.fixture
def form_store(tmp_path: Path):
    path = tmp_path / "forms.sqlite3"
    return lambda: SQLiteThreadStore[RequestContext](path), DEFAULT_CONTEXT


async def test_finish_turn_persists_disposition_and_ignores_late_results(form_store):
    open_store, context = form_store
    store = open_store()
    reader = open_store()
    thread = make_thread()
    thread_id = thread.id
    await store.begin_turn(thread_id, "abandoned", context, create_thread=thread)

    # A failed producer cannot finish a turn that never started.
    assert (
        await reader.finish_turn(thread_id, "abandoned", TurnOutcome.FAILED, context)
        is TurnState.ACCEPTED
    )
    assert (
        await store.finish_turn(thread_id, "abandoned", TurnOutcome.CANCELLED, context)
        is TurnState.ABANDONED
    )
    assert (
        await reader.load_turn_state(thread_id, "abandoned", context)
        is TurnState.ABANDONED
    )

    await store.begin_turn(thread_id, "waiting", context)
    await store.start_turn(thread_id, "waiting", context)
    for item_id in ("first-form", "second-form"):
        form = StructuredInputItem(
            id=item_id, thread_id=thread_id, created_at=thread.created_at, inputs=[]
        )
        await store.add_thread_item(thread_id, form, context, turn_id="waiting")
        if item_id == "first-form":
            await store.claim_pending_item(
                thread_id, form, form.model_copy(update={"status": "answered"}), context
            )
    assert (
        await reader.finish_turn(thread_id, "waiting", TurnOutcome.COMPLETED, context)
        is TurnState.WAITING
    )
    assert (
        await store.finish_turn(thread_id, "waiting", TurnOutcome.FAILED, context)
        is TurnState.WAITING
    )

    await reader.begin_turn(thread_id, "next", context)
    assert (
        await store.finish_turn(thread_id, "waiting", TurnOutcome.COMPLETED, context)
        is TurnState.SUPERSEDED
    )
    assert (
        await reader.load_turn_state(thread_id, "waiting", context)
        is TurnState.SUPERSEDED
    )


@pytest.mark.parametrize("write", ["add", "upsert_new", "upsert_existing"])
async def test_active_turn_accepts_only_its_own_form(form_store, write):
    open_store, context = form_store
    store = open_store()
    thread = make_thread()
    older = StructuredInputItem(
        id="older", thread_id=thread.id, created_at=thread.created_at, inputs=[]
    )
    current = older.model_copy(update={"id": "current"})
    await store.begin_turn(thread.id, "first", context, create_thread=thread)
    await store.start_turn(thread.id, "first", context)
    await store.add_thread_item(thread.id, older, context, turn_id="first")
    if write == "upsert_existing":
        await store.add_thread_item(thread.id, current, context, turn_id="first")

    await store.begin_turn(thread.id, "second", context)
    await store.start_turn(thread.id, "second", context)
    issue_form = store.add_thread_item if write == "add" else store.save_item
    await issue_form(thread.id, current, context, turn_id="second")

    reader = open_store()
    with pytest.raises(ConflictError):
        await reader.claim_pending_item(
            thread.id,
            older,
            older.model_copy(update={"status": "answered"}),
            context,
            next_turn_id="reply",
        )
    assert await reader.load_item(thread.id, older.id, context) == older
    assert (
        await reader.load_turn_state(thread.id, "second", context) == TurnState.RUNNING
    )
    answer = current.model_copy(update={"status": "answered"})
    assert (
        await reader.claim_pending_item(
            thread.id, current, answer, context, next_turn_id="reply"
        )
        == "reply"
    )
    assert await reader.load_item(thread.id, current.id, context) == answer
    assert (
        await reader.load_turn_state(thread.id, "reply", context) == TurnState.ACCEPTED
    )


async def test_reopening_an_answered_form_requires_an_explicit_owner(form_store):
    open_store, context = form_store
    store = open_store()
    thread = make_thread()
    pending = StructuredInputItem(
        id="form", thread_id=thread.id, created_at=thread.created_at, inputs=[]
    )
    answered = pending.model_copy(update={"status": "answered"})
    await store.begin_turn(thread.id, "owner", context, create_thread=thread)
    await store.start_turn(thread.id, "owner", context)
    await store.add_thread_item(thread.id, pending, context, turn_id="owner")
    await store.claim_pending_item(thread.id, pending, answered, context)

    await store.save_item(thread.id, pending, context)
    with pytest.raises(ConflictError):
        await store.claim_pending_item(thread.id, pending, answered, context)
    await store.save_item(thread.id, pending, context, turn_id="owner")
    await store.claim_pending_item(thread.id, pending, answered, context)
    assert await store.load_item(thread.id, pending.id, context) == answered


@pytest.mark.asyncio
async def test_reopen_pages_tied_timestamps_by_admission_order(tmp_path: Path):
    path = tmp_path / "turns.sqlite3"
    thread = make_thread()
    store = SQLiteThreadStore[RequestContext](path)
    await seed_thread(store, thread, DEFAULT_CONTEXT)
    instant = datetime.now(UTC)
    for item_id, offset in (("b", timedelta()), ("a", timedelta(hours=-3))):
        await store.add_thread_item(
            thread.id,
            AssistantMessageItem(
                id=item_id,
                thread_id=thread.id,
                created_at=instant.astimezone(timezone(offset)),
                content=[],
            ),
            DEFAULT_CONTEXT,
        )

    reopened = SQLiteThreadStore[RequestContext](path)
    assert await reopened.load_thread(thread.id, DEFAULT_CONTEXT) == thread
    page = await reopened.load_thread_items(thread.id, None, 1, "asc", DEFAULT_CONTEXT)
    assert [item.id for item in page.data] == ["b"]
    second_page = await reopened.load_thread_items(
        thread.id, page.after, 1, "asc", DEFAULT_CONTEXT
    )
    assert [item.id for item in second_page.data] == ["a"]


@pytest.mark.asyncio
async def test_sqlite_lifecycle_reopens_with_private_invocation_separate_from_item(
    tmp_path: Path,
):
    path = tmp_path / "callbacks.sqlite3"
    context = DEFAULT_CONTEXT
    thread = make_thread()
    initial = SQLiteThreadStore[RequestContext](path)
    await initial.begin_turn(thread.id, "parent", context, create_thread=thread)
    await initial.start_turn(thread.id, "parent", context)
    active = ClientToolCallItem(
        id="active",
        thread_id=thread.id,
        created_at=thread.created_at,
        name="example",
        arguments={"value": "active"},
    )
    invocation = tool_invocation(active, "parent").model_copy(
        update={
            "model_continuation": ClientToolContinuation(
                adapter="example.provider", version=2, payload="private-native-state"
            )
        }
    )
    invalid_invocation = invocation.model_copy(
        update={"continuation_turn_id": "prefilled"}
    )
    with pytest.raises(ValueError, match="must be pending"):
        await initial.register_client_tool_call(
            thread.id, active, invalid_invocation, context
        )
    with pytest.raises(ConflictError, match="registration and completion"):
        await initial.add_thread_item(thread.id, active, context, turn_id="parent")
    with pytest.raises(NotFoundError):
        await initial.load_item(thread.id, active.id, context)
    await initial.register_client_tool_call(thread.id, active, invocation, context)
    await initial.finish_turn(thread.id, "parent", TurnOutcome.WAITING, context)
    with closing(sqlite3.connect(path)) as connection, connection:
        (transcript,) = connection.execute(
            "SELECT data FROM items WHERE id = ?", (active.id,)
        ).fetchone()
    assert "call_active" not in transcript
    assert "private-native-state" not in transcript
    assert "model_continuation" not in transcript
    reopened = SQLiteThreadStore[RequestContext](path)
    assert await reopened.load_item(thread.id, active.id, context) == active
    assert (
        await reopened.load_client_tool_invocation(thread.id, active.id, context)
        == invocation
    )
    assert (
        await reopened.load_client_tool_status(thread.id, active.id, context)
        == "pending"
    )
    with pytest.raises(NotFoundError):
        await reopened.load_client_tool_invocation(
            thread.id, active.id, ALTERNATIVE_CONTEXT
        )
    public = await reopened.load_thread_items(
        thread.id, None, 2, "asc", context, include_hidden=False
    )
    assert public.data == [active]
    assert not public.has_more

    loaded_thread, completed, claimed = await reopened.claim_client_tool(
        thread.id, active.id, "current", context, next_turn_id="next"
    )
    assert loaded_thread == thread
    assert completed == active.model_copy(
        update={"status": "completed", "output": "current"}
    )
    expected = invocation.model_copy(update={"continuation_turn_id": "next"})
    assert claimed == expected
    assert (
        await initial.load_client_tool_invocation(thread.id, active.id, context)
        == expected
    )
    assert (
        await reopened.load_turn_state(thread.id, "parent", context)
        is TurnState.WAITING
    )
    assert (
        await reopened.load_turn_state(thread.id, "next", context) is TurnState.ACCEPTED
    )
    assert (
        await initial.load_client_tool_status(thread.id, active.id, context)
        == "completed"
    )
    assert await initial.load_item(thread.id, active.id, context) == completed


@pytest.mark.asyncio
async def test_sqlite_only_one_client_tool_registers_across_connections(tmp_path: Path):
    path = tmp_path / "client-tool-race.sqlite"
    first_store = SQLiteThreadStore[RequestContext](path)
    second_store = SQLiteThreadStore[RequestContext](path)
    thread = make_thread()
    context = DEFAULT_CONTEXT
    await first_store.begin_turn(thread.id, "parent", context, create_thread=thread)
    await first_store.start_turn(thread.id, "parent", context)
    barrier = Barrier(2, timeout=5)

    def register(store: SQLiteThreadStore[RequestContext], item_id: str) -> bool:
        item = ClientToolCallItem(
            id=item_id,
            thread_id=thread.id,
            created_at=thread.created_at,
            name="example",
            arguments={},
        )
        barrier.wait()
        try:
            asyncio.run(
                store.register_client_tool_call(
                    thread.id, item, tool_invocation(item, "parent"), context
                )
            )
        except ConflictError:
            return False
        return True

    results = await asyncio.gather(
        asyncio.to_thread(register, first_store, "first"),
        asyncio.to_thread(register, second_store, "second"),
    )
    assert results.count(True) == 1
    winner = ("first", "second")[results.index(True)]
    page = await second_store.load_thread_items(thread.id, None, 10, "asc", context)
    assert [item.id for item in page.data] == [winner]
    assert (
        await second_store.load_client_tool_status(thread.id, winner, context)
        == "pending"
    )
    loser = ("first", "second")[results.index(False)]
    with pytest.raises(NotFoundError):
        await first_store.load_client_tool_invocation(thread.id, loser, context)

    await first_store.finish_turn(thread.id, "parent", TurnOutcome.FAILED, context)
    assert (
        await second_store.load_client_tool_status(thread.id, winner, context)
        == "cancelled"
    )
    assert not (
        await second_store.load_thread_items(
            thread.id, None, 10, "asc", context, include_hidden=False
        )
    ).data


@pytest.mark.asyncio
async def test_save_user_message_cancels_unfinished_callback(tmp_path: Path):
    store = SQLiteThreadStore[RequestContext](tmp_path / "callbacks.sqlite3")
    context = DEFAULT_CONTEXT
    thread = make_thread()
    await store.begin_turn(thread.id, "parent", context, create_thread=thread)
    await store.start_turn(thread.id, "parent", context)
    tool = ClientToolCallItem(
        id="tool",
        thread_id=thread.id,
        created_at=thread.created_at,
        name="example",
        arguments={},
    )
    continuation = ClientToolContinuation(
        adapter="example.provider", version=1, payload="private-native-state"
    )
    invocation = tool_invocation(tool, "parent").model_copy(
        update={"model_continuation": continuation}
    )
    await store.register_client_tool_call(thread.id, tool, invocation, context)
    saved = await store.load_client_tool_invocation(thread.id, tool.id, context)
    assert saved.model_continuation == continuation
    assert "private-native-state" not in repr(continuation)
    user_message = UserMessageItem(
        id="user",
        thread_id=thread.id,
        created_at=thread.created_at + timedelta(seconds=1),
        content=[],
        inference_options=InferenceOptions(),
    )
    await store.save_item(thread.id, user_message, context)
    assert (
        await store.load_client_tool_status(thread.id, tool.id, context) == "cancelled"
    )
    visible = await store.load_thread_items(
        thread.id, None, 1, "desc", context, include_hidden=False
    )
    assert visible.data == [user_message]
    assert not visible.has_more
    assert await store.load_item(thread.id, tool.id, context) == tool


async def test_worker_failure_while_cancelling_preserves_cancellation(
    tmp_path, monkeypatch, caplog
):
    store = SQLiteThreadStore[RequestContext](tmp_path / "threads.db")
    entered, release = Event(), Event()

    def unavailable():
        entered.set()
        if not release.wait(timeout=5):
            raise TimeoutError("test worker timed out")
        raise sqlite3.OperationalError("private database details")

    monkeypatch.setattr(store, "_create_connection", unavailable)
    task = asyncio.create_task(store.load_thread("thread", DEFAULT_CONTEXT))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    (record,) = [r for r in caplog.records if r.name == "turnspan"]
    assert record.turnspan_stage == "settle_cancelled_sqlite_work"
    assert record.turnspan_exception_type == "OperationalError"
    assert record.exc_info is None
    assert "private database details" not in caplog.text


@pytest.mark.parametrize("store_implementation", ["sqlite", "sequential_default"])
async def test_batch_removals_respect_turn_and_thread_scope(
    tmp_path: Path, store_implementation: str
):
    store = SQLiteStore(tmp_path / "rollback.sqlite")
    # A custom store can inherit the standard batch implementation.
    delete = (
        SQLiteStore.delete_thread_items
        if store_implementation == "sqlite"
        else ThreadStore.delete_thread_items
    )
    thread = make_thread("preview")
    other = make_thread("other")
    for record in (thread, other):
        await seed_thread(store, record, DEFAULT_CONTEXT)
        await store.add_thread_item(
            record.id,
            StructuredInputItem(
                id=f"form-{record.id}",
                thread_id=record.id,
                created_at=record.created_at,
                inputs=[],
            ),
            DEFAULT_CONTEXT,
        )
    await store.begin_turn(thread.id, "old", DEFAULT_CONTEXT)
    await store.start_turn(thread.id, "old", DEFAULT_CONTEXT)
    await store.begin_turn(thread.id, "current", DEFAULT_CONTEXT)
    await store.start_turn(thread.id, "current", DEFAULT_CONTEXT)
    with pytest.raises(ConflictError):
        await delete(
            store, thread.id, ("form-preview",), DEFAULT_CONTEXT, turn_id="old"
        )
    with pytest.raises(ConflictError):
        await delete(
            store, thread.id, ("form-preview",), ALTERNATIVE_CONTEXT, turn_id="current"
        )
    assert await store.load_item(thread.id, "form-preview", DEFAULT_CONTEXT)
    await delete(
        store,
        thread.id,
        ("form-preview", "form-other", "missing"),
        DEFAULT_CONTEXT,
        turn_id="current",
    )
    with pytest.raises(NotFoundError):
        await store.load_item(thread.id, "form-preview", DEFAULT_CONTEXT)
    assert await store.load_item(other.id, "form-other", DEFAULT_CONTEXT)
