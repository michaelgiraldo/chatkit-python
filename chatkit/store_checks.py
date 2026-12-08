"""Checks for application implementations of :class:`ThreadStore`."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import uuid4

from ._client_tools import require_client_tool_store
from .models import (
    ClientToolCallItem,
    HiddenContextItem,
    InferenceOptions,
    SDKHiddenContextItem,
    StructuredInputItem,
    ThreadMetadata,
    UserMessageItem,
    UserMessageTextContent,
)
from .store import ConflictError, NotFoundError, PendingTurnItem, ThreadStore
from .turns import ClientToolInvocation, TurnOutcome, TurnState


def _reuse_context[TContext](context: TContext) -> TContext:
    return context


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


async def _check_item_pagination[TContext](
    store: ThreadStore[TContext],
    thread_id: str,
    new_context: Callable[[], TContext],
    stored_ids: list[str],
    *,
    exclude_ids: frozenset[str] = frozenset(),
) -> None:
    scope = "browser-visible" if exclude_ids else "stored"
    expected = [item_id for item_id in stored_ids if item_id not in exclude_ids]
    for order, ordered_ids in (("asc", expected), ("desc", expected[::-1])):
        cursor = None
        for index, item_id in enumerate(ordered_ids):
            page = await store.load_thread_items(
                thread_id,
                cursor,
                1,
                order,
                new_context(),
                include_hidden=not exclude_ids,
            )
            more_items = index < len(ordered_ids) - 1
            _require(
                [item.id for item in page.data] == [item_id]
                and page.has_more == more_items
                and (page.after is not None) == more_items
                and page.after not in exclude_ids,
                f"Unexpected item or cursor in {scope} {order} history at page {index + 1}",
            )
            cursor = page.after


@asynccontextmanager
async def _disposable_thread[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    new_context: Callable[[], TContext],
    *,
    check_thread_deletion: bool,
) -> AsyncGenerator[ThreadMetadata]:
    context = new_context()
    thread = ThreadMetadata(
        id=store.generate_thread_id(context),
        created_at=datetime.now(UTC),
        metadata={"kept": True, "remove": True},
    )
    seed_turn_id = str(uuid4())
    await store.begin_turn(thread.id, seed_turn_id, context, create_thread=thread)
    await store.finish_turn(thread.id, seed_turn_id, TurnOutcome.CANCELLED, context)
    try:
        yield thread
    finally:
        if check_thread_deletion:
            await store.delete_thread(thread.id, new_context())
    if check_thread_deletion:
        try:
            await peer.load_thread(thread.id, new_context())
        except NotFoundError:
            pass
        else:
            raise AssertionError(
                "A deleted thread must be unavailable across store instances"
            )


async def _race_claims[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    new_context: Callable[[], TContext],
    pending: PendingTurnItem,
    first: PendingTurnItem,
    second: PendingTurnItem,
) -> tuple[str, ClientToolInvocation | None]:
    claim_ids = str(uuid4()), str(uuid4())
    first_context, second_context = new_context(), new_context()

    async def claim(
        backend: ThreadStore[TContext],
        replacement: PendingTurnItem,
        context: TContext,
        next_turn_id: str,
    ) -> ClientToolInvocation | None:
        if isinstance(replacement, ClientToolCallItem):
            tools = require_client_tool_store(backend)
            _, _, invocation = await tools.claim_client_tool(
                pending.thread_id,
                pending.id,
                replacement.output,
                context,
                next_turn_id=next_turn_id,
            )
            return invocation
        assert isinstance(pending, StructuredInputItem)
        await backend.claim_pending_item(
            pending.thread_id, pending, replacement, context, next_turn_id=next_turn_id
        )
        return None

    outcomes = await asyncio.gather(
        claim(store, first, first_context, claim_ids[0]),
        claim(peer, second, second_context, claim_ids[1]),
        return_exceptions=True,
    )
    winners = [
        (claim_id, replacement, outcome)
        for claim_id, replacement, outcome in zip(
            claim_ids, (first, second), outcomes, strict=True
        )
        if not isinstance(outcome, BaseException)
    ]
    _require(
        len(winners) == 1
        and sum(isinstance(outcome, ConflictError) for outcome in outcomes) == 1,
        f"A pending {pending.type} must have exactly one claimant and one conflict",
    )
    ((claim_id, replacement, result),) = winners
    saved = await peer.load_item(pending.thread_id, pending.id, new_context())
    _require(saved == replacement, f"The winning {pending.type} claim must be saved")
    return claim_id, result


async def _check_retry[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    new_context: Callable[[], TContext],
    thread_id: str,
    target_id: str,
    later_ids: list[str],
) -> None:
    target = await store.truncate_after(thread_id, target_id, new_context())
    remaining = await peer.load_thread_items(thread_id, None, 10, "asc", new_context())
    _require(
        target.id == target_id
        and [item.id for item in remaining.data] == [target_id]
        and not remaining.has_more
        and remaining.after is None,
        "Retry must remove every later item from paginated history",
    )
    for item_id in later_ids:
        try:
            await peer.load_item(thread_id, item_id, new_context())
        except NotFoundError:
            continue
        raise AssertionError("Retry must hide each truncated item from direct reads")


async def _check_structured_input[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    new_context: Callable[[], TContext],
    thread: ThreadMetadata,
) -> str:
    form_context = new_context()
    form = StructuredInputItem(
        id=store.generate_item_id("task", thread, form_context),
        thread_id=thread.id,
        created_at=thread.created_at + timedelta(seconds=2),
        inputs=[],
    )
    await store.add_thread_item(thread.id, form, form_context)
    active_turn = str(uuid4())
    active_context = new_context()
    await store.begin_turn(thread.id, active_turn, active_context)
    answered = form.model_copy(update={"status": "answered"})
    for active_state in (TurnState.ACCEPTED, TurnState.RUNNING):
        if active_state == TurnState.RUNNING:
            await store.start_turn(thread.id, active_turn, active_context)
        try:
            await peer.claim_pending_item(
                thread.id, form, answered, new_context(), next_turn_id=str(uuid4())
            )
        except ConflictError:
            pass
        else:
            raise AssertionError(f"A form claim replaced the {active_state} turn")
        _require(
            await peer.load_turn_state(thread.id, active_turn, new_context())
            == active_state
            and await peer.load_item(thread.id, form.id, new_context()) == form,
            "A rejected form claim must preserve the active turn and pending form",
        )
    await store.finish_turn(
        thread.id, active_turn, TurnOutcome.COMPLETED, active_context
    )
    _, result = await _race_claims(
        store,
        peer,
        new_context,
        form,
        answered,
        form.model_copy(update={"status": "skipped"}),
    )
    _require(result is None, "A form claim must return no private invocation")
    return form.id


async def check_thread_store[TContext](
    store: ThreadStore[TContext],
    context: TContext,
    *,
    other_context: TContext,
    peer: ThreadStore[TContext] | None = None,
    context_factory: Callable[[TContext], TContext] | None = None,
    check_structured_input: bool = True,
    check_retry: bool = True,
    check_thread_deletion: bool = True,
) -> None:
    """Check core thread storage and the optional operations the app supports.

    Run against a disposable database with contexts for two distinct users.
    Supply an independent store instance sharing that database to check
    concurrent operations across connections. Set check_structured_input,
    check_retry, or check_thread_deletion to False for an unavailable operation.
    If thread deletion is disabled, dispose of the database to remove the
    synthetic thread. A failed condition raises an informative AssertionError.

    With context_factory, each simulated request gets a context built from its
    visitor's template. Without it, the two supplied contexts are reused.
    """
    peer = peer if peer is not None else store
    fresh = _reuse_context if context_factory is None else context_factory
    new_context: Callable[[], TContext] = partial(fresh, context)
    async with _disposable_thread(
        store, peer, new_context, check_thread_deletion=check_thread_deletion
    ) as thread:
        created_at = thread.created_at
        try:
            await peer.load_thread(thread.id, fresh(other_context))
        except NotFoundError:
            pass
        else:
            raise AssertionError("Another user's context can load this thread")

        async with asyncio.TaskGroup() as patches:
            patches.create_task(
                store.patch_thread(thread.id, {"title": "Renamed"}, new_context())
            )
            patches.create_task(
                peer.patch_thread(
                    thread.id,
                    {"metadata_set": {"saved": True}, "metadata_delete": ("remove",)},
                    new_context(),
                )
            )
        patched = await store.load_thread(thread.id, new_context())
        _require(
            patched.title == "Renamed"
            and patched.metadata == {"kept": True, "saved": True},
            "Concurrent field patches must preserve unrelated state",
        )

        older_turn, newer_turn = str(uuid4()), str(uuid4())
        older_context = new_context()
        await store.begin_turn(thread.id, older_turn, older_context)
        await store.start_turn(thread.id, older_turn, older_context)
        newer_context = new_context()
        await peer.begin_turn(thread.id, newer_turn, newer_context)
        try:
            await store.patch_thread(
                thread.id, {"title": "Stale title"}, older_context, turn_id=older_turn
            )
        except ConflictError:
            pass
        else:
            raise AssertionError("A superseded turn can still patch the thread")
        _require(
            await peer.load_turn_state(thread.id, older_turn, new_context())
            == TurnState.SUPERSEDED,
            "The older turn must retain its superseded state",
        )
        _require(
            await store.finish_turn(
                thread.id, newer_turn, TurnOutcome.CANCELLED, newer_context
            )
            == TurnState.ABANDONED,
            "Closing an accepted turn must record that it never started",
        )

        item_ids = set()
        for text in ("First message", "Second message", "Third message"):
            message_context = new_context()
            message = UserMessageItem(
                id=store.generate_item_id("message", thread, message_context),
                thread_id=thread.id,
                created_at=created_at,
                content=[UserMessageTextContent(text=text)],
                inference_options=InferenceOptions(),
            )
            await store.add_thread_item(thread.id, message, message_context)
            item_ids.add(message.id)
        _require(len(item_ids) == 3, "Item ID generation returned a duplicate")

        ascending = await peer.load_thread_items(
            thread.id, None, 3, "asc", new_context()
        )
        ascending_ids = [item.id for item in ascending.data]
        _require(
            len(ascending_ids) == len(item_ids) and set(ascending_ids) == item_ids,
            "Pagination must return each item with a tied timestamp once",
        )

        form_ids = []
        if check_structured_input:
            form_ids.append(
                await _check_structured_input(store, peer, new_context, thread)
            )

        note_context = new_context()
        app_note = HiddenContextItem(
            id=str(uuid4()),
            thread_id=thread.id,
            created_at=created_at + timedelta(seconds=1),
            content="App context",
        )
        sdk_note = SDKHiddenContextItem(
            id=store.generate_item_id("sdk_hidden_context", thread, note_context),
            thread_id=thread.id,
            created_at=created_at + timedelta(seconds=3),
            content="SDK context",
        )
        for note in (app_note, sdk_note):
            await store.add_thread_item(thread.id, note, note_context)
        message_context = new_context()
        last_message = UserMessageItem(
            id=store.generate_item_id("message", thread, message_context),
            thread_id=thread.id,
            created_at=created_at + timedelta(seconds=4),
            content=[UserMessageTextContent(text="Last message")],
            inference_options=InferenceOptions(),
        )
        await store.add_thread_item(thread.id, last_message, message_context)
        stored_ids = [
            *ascending_ids,
            app_note.id,
            *form_ids,
            sdk_note.id,
            last_message.id,
        ]
        await _check_item_pagination(peer, thread.id, new_context, stored_ids)
        await _check_item_pagination(
            peer,
            thread.id,
            new_context,
            stored_ids,
            exclude_ids=frozenset({app_note.id, sdk_note.id}),
        )
        if check_retry:
            await _check_retry(
                store,
                peer,
                new_context,
                thread.id,
                ascending_ids[0],
                stored_ids[1:],
            )


async def check_client_tool_store[TContext](
    store: ThreadStore[TContext],
    context: TContext,
    *,
    other_context: TContext,
    peer: ThreadStore[TContext] | None = None,
    context_factory: Callable[[TContext], TContext] | None = None,
    check_retry: bool = True,
    check_thread_deletion: bool = True,
) -> None:
    """Check the optional browser-tool store contract using a disposable thread.

    Run this alongside check_thread_store for stores that support browser callbacks.
    Pass two distinct users and, optionally, a second connection to the same database.
    context_factory, check_retry, and check_thread_deletion work as in check_thread_store.
    """
    store = require_client_tool_store(store)
    peer = store if peer is None else require_client_tool_store(peer)
    fresh = _reuse_context if context_factory is None else context_factory
    new_context: Callable[[], TContext] = partial(fresh, context)
    async with _disposable_thread(
        store, peer, new_context, check_thread_deletion=check_thread_deletion
    ) as thread:
        anchor_context = new_context()
        anchor = UserMessageItem(
            id=store.generate_item_id("message", thread, anchor_context),
            thread_id=thread.id,
            created_at=thread.created_at,
            content=[UserMessageTextContent(text="Start a tool call")],
            inference_options=InferenceOptions(),
        )
        await store.add_thread_item(thread.id, anchor, anchor_context)

        async def register_tool() -> tuple[ClientToolCallItem, ClientToolInvocation]:
            owner = str(uuid4())
            turn_context = new_context()
            await store.begin_turn(thread.id, owner, turn_context)
            await store.start_turn(thread.id, owner, turn_context)
            item = ClientToolCallItem(
                id=store.generate_item_id("tool_call", thread, turn_context),
                thread_id=thread.id,
                created_at=thread.created_at + timedelta(seconds=1),
                name="store_check",
                arguments={},
            )
            invocation = ClientToolInvocation(
                item_id=item.id,
                thread_id=thread.id,
                turn_id=owner,
                call_id=f"call_{owner}",
            )
            await store.register_client_tool_call(
                thread.id, item, invocation, turn_context
            )
            return item, invocation

        tool, invocation = await register_tool()
        _require(
            await peer.load_client_tool_status(thread.id, tool.id, new_context())
            == "pending"
            and await peer.load_client_tool_invocation(
                thread.id, tool.id, new_context()
            )
            == invocation,
            "A pending callback and its private invocation must be readable across store instances",
        )
        try:
            await peer.load_client_tool_invocation(
                thread.id, tool.id, fresh(other_context)
            )
        except NotFoundError:
            pass
        else:
            raise AssertionError("Another user can read the private invocation")

        note_context = new_context()
        hidden = SDKHiddenContextItem(
            id=store.generate_item_id("sdk_hidden_context", thread, note_context),
            thread_id=thread.id,
            created_at=thread.created_at + timedelta(seconds=2),
            content="Internal store check",
        )
        await peer.add_thread_item(thread.id, hidden, note_context)
        winner_id, claimed = await _race_claims(
            store,
            peer,
            new_context,
            tool,
            tool.model_copy(update={"status": "completed", "output": "one"}),
            tool.model_copy(update={"status": "completed", "output": "two"}),
        )
        _require(
            claimed == invocation.model_copy(update={"continuation_turn_id": winner_id})
            and await peer.load_client_tool_invocation(
                thread.id, tool.id, new_context()
            )
            == claimed,
            "The winning callback must bind the same private invocation and turn",
        )
        _require(
            await peer.load_client_tool_status(thread.id, tool.id, new_context())
            == "completed",
            "The callback lifecycle must complete with the winning claim",
        )
        if check_retry:
            cancelled, _ = await register_tool()
            await _check_retry(
                store,
                peer,
                new_context,
                thread.id,
                anchor.id,
                [tool.id, hidden.id, cancelled.id],
            )
            _require(
                await peer.load_client_tool_status(
                    thread.id, cancelled.id, new_context()
                )
                == "cancelled",
                "Retry must close active callbacks and retain their lifecycle",
            )
            await store.add_thread_item(thread.id, hidden, new_context())
        explicitly_cancelled, _ = await register_tool()
        await peer.cancel_client_tool_call(
            thread.id, explicitly_cancelled.id, new_context()
        )
        visible = await peer.load_thread_items(
            thread.id, None, 1, "desc", new_context(), include_hidden=False
        )
        latest_visible_id = anchor.id if check_retry else tool.id
        has_more = not check_retry
        _require(
            [item.id for item in visible.data] == [latest_visible_id]
            and visible.has_more == has_more
            and (visible.after is not None) == has_more,
            "Visible history must exclude hidden and cancelled items before applying the page limit",
        )
