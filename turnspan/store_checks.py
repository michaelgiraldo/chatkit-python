"""Checks for application implementations of :class:`ThreadStore`."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import uuid4

from agents import __version__ as _AGENTS_SDK_VERSION

from ._client_tools import require_client_tool_store
from .errors import (
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    ThreadInactiveError,
    TurnSupersededError,
)
from .execution import EffectOutcome, ExecutionAttempt, NextStep, WaitReason
from .memory import ModelHistory
from .models import (
    ActiveStatus,
    AssistantMessageContent,
    AssistantMessageItem,
    ClientToolCallItem,
    ClosedStatus,
    HiddenContextItem,
    InferenceOptions,
    LockedStatus,
    SDKHiddenContextItem,
    StructuredInputAnswer,
    StructuredInputItem,
    StructuredInputMultipleChoice,
    StructuredInputMultipleChoiceOption,
    ThreadMetadata,
    UserMessageItem,
    UserMessageTextContent,
    WidgetItem,
)
from .operations import StructuredInputAnswerSubmission, StructuredInputSubmission
from .store import ApprovalThreadStore, ClientToolThreadStore, ThreadStore
from .turns import ApprovalCheckpoint, ClientToolInvocation, TurnOutcome, TurnState
from .widgets import Card, Text


def _reuse_context[TContext](context: TContext) -> TContext:
    return context


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


@contextmanager
def _expect_superseded(operation: str) -> Iterator[None]:
    try:
        yield
    except TurnSupersededError:
        return
    except ConflictError as exc:
        raise AssertionError(
            f"{operation} must raise TurnSupersededError when a turn loses ownership"
        ) from exc
    raise AssertionError(f"{operation} accepted a superseded turn")


@asynccontextmanager
async def _expect_inactive[TContext](
    store: ThreadStore[TContext],
    thread_id: str,
    new_context: Callable[[], TContext],
    operation: str,
    status: LockedStatus | ClosedStatus,
) -> AsyncGenerator[None]:
    await store.patch_thread(thread_id, {"status": status}, new_context())
    try:
        yield
    except ThreadInactiveError:
        pass
    else:
        raise AssertionError(f"{operation} accepted a {status.type} thread")
    finally:
        await store.patch_thread(thread_id, {"status": ActiveStatus()}, new_context())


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


async def _race_claims[T](kind: str, first: Awaitable[T], second: Awaitable[T]) -> T:
    outcomes = await asyncio.gather(first, second, return_exceptions=True)
    winners = [
        outcome for outcome in outcomes if not isinstance(outcome, BaseException)
    ]
    _require(
        len(winners) == 1
        and sum(isinstance(outcome, ConflictError) for outcome in outcomes) == 1,
        f"A pending {kind} must have exactly one claimant and one conflict",
    )
    return winners[0]


async def _check_retry[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    new_context: Callable[[], TContext],
    thread_id: str,
    target_id: str,
    later_ids: list[str],
) -> None:
    target = await store.load_retry_target(thread_id, target_id, new_context())
    _require(
        target.message.id == target_id
        and target.message.thread_id == thread_id
        and await peer.load_item(thread_id, later_ids[-1], new_context()) is not None,
        "Reading a retry target must preserve the selected branch",
    )
    turn_id = str(uuid4())
    async with _expect_inactive(
        store, thread_id, new_context, "begin_retry", LockedStatus()
    ):
        await peer.begin_retry(thread_id, turn_id, new_context(), target=target)
    # A valid revision may include metadata. Reload after unlocking.
    target = await store.load_retry_target(thread_id, target_id, new_context())
    await peer.begin_retry(thread_id, turn_id, new_context(), target=target)
    try:
        await store.begin_retry(thread_id, str(uuid4()), new_context(), target=target)
    except ConflictError:
        pass
    else:
        raise AssertionError("A stale retry must not replace a new owner")
    _require(
        await store.load_turn_state(thread_id, turn_id, new_context())
        is TurnState.ACCEPTED,
        "A retry must accept its successor and fence stale claims",
    )
    await _check_item_pagination(peer, thread_id, new_context, [target_id, *later_ids])
    await store.finish_turn(thread_id, turn_id, TurnOutcome.CANCELLED, new_context())
    await _check_item_pagination(peer, thread_id, new_context, [target_id, *later_ids])
    _require(
        await peer.load_item(thread_id, later_ids[-1], new_context()) is not None,
        "An abandoned retry must preserve direct reads of the old branch",
    )
    target = await store.load_retry_target(thread_id, target_id, new_context())
    turn_id = str(uuid4())
    await peer.begin_retry(thread_id, turn_id, new_context(), target=target)
    await store.start_turn(thread_id, turn_id, new_context())
    await peer.finish_turn(thread_id, turn_id, TurnOutcome.COMPLETED, new_context())
    remaining = await peer.load_thread_items(thread_id, None, 10, "asc", new_context())
    _require(
        remaining.data == [target.message]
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
        inputs=[
            StructuredInputMultipleChoice(
                id="size",
                question="Which size?",
                options=[
                    StructuredInputMultipleChoiceOption(value=size)
                    for size in ("Small", "Large")
                ],
            )
        ],
    )
    await store.add_thread_item(thread.id, form, form_context)

    async def submit(
        backend: ThreadStore[TContext], expected: StructuredInputItem, *values: str
    ) -> tuple[str, str | None, StructuredInputItem]:
        submission = StructuredInputSubmission(
            answers={"size": StructuredInputAnswerSubmission(values=list(values))}
        )
        # The server displays only the first value for a single-choice question.
        replacement = form.model_copy(deep=True)
        replacement.status = "answered"
        replacement.inputs[0].answer = StructuredInputAnswer(values=[values[0]])
        proposed = str(uuid4())
        successor = await backend.claim_pending_item(
            thread.id,
            expected,
            replacement,
            new_context(),
            next_turn_id=proposed,
            submission=submission,
        )
        return proposed, successor, replacement

    active_turn = str(uuid4())
    active_context = new_context()
    await store.begin_turn(thread.id, active_turn, active_context)
    newer = form.model_copy(
        update={"id": store.generate_item_id("task", thread, active_context)}
    )
    for active_state in (TurnState.ACCEPTED, TurnState.RUNNING, TurnState.WAITING):
        if active_state == TurnState.WAITING:
            await store.add_thread_item(
                thread.id, newer, active_context, turn_id=active_turn
            )
            await store.finish_turn(
                thread.id, active_turn, TurnOutcome.COMPLETED, active_context
            )
        if active_state == TurnState.RUNNING:
            await store.start_turn(thread.id, active_turn, active_context)
        try:
            await submit(peer, form, "Small")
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
    # Resolve newer work before attempting an older form.
    resumed = str(uuid4())
    await store.begin_turn(thread.id, resumed, new_context())
    await store.start_turn(thread.id, resumed, new_context())
    await store.delete_thread_item(thread.id, newer.id, new_context(), turn_id=resumed)
    await store.finish_turn(thread.id, resumed, TurnOutcome.COMPLETED, new_context())
    async with _expect_inactive(
        store, thread.id, new_context, "claim_pending_item", ClosedStatus()
    ):
        await submit(peer, form, "Small")
    proposed, successor, answered = await _race_claims(
        form.type, submit(store, form, "Small"), submit(peer, form, "Large")
    )
    _require(
        successor == proposed
        and await peer.load_turn_state(thread.id, proposed, new_context())
        is TurnState.ACCEPTED,
        "A form claim must accept and return the proposed successor",
    )
    saved = await peer.load_item(thread.id, form.id, new_context())
    _require(saved == answered, "The winning form answer must be saved")
    assert isinstance(saved, StructuredInputItem)
    answer = saved.inputs[0].answer
    assert answer is not None
    (winner,) = answer.values
    other = "Large" if winner == "Small" else "Small"
    _, replay, _ = await submit(peer, saved, winner)
    _require(replay == proposed, "A form replay must return the original successor")
    continuation = new_context()
    await peer.start_turn(thread.id, proposed, continuation)
    await peer.finish_turn(thread.id, proposed, TurnOutcome.COMPLETED, continuation)
    _, completed_replay, _ = await submit(store, saved, winner)
    _require(
        completed_replay == proposed,
        "A form replay must recover the completed successor",
    )
    for values, change in (((other,), "answer"), ((winner, other), "submission")):
        try:
            await submit(store, saved, *values)
        except ConflictError:
            pass
        else:
            raise AssertionError(
                f"A different {change} must conflict with the accepted form"
            )
    _require(
        await peer.load_item(thread.id, form.id, new_context()) == saved
        and await peer.load_turn_state(thread.id, proposed, new_context())
        is TurnState.COMPLETED,
        "Replays and conflicts must preserve the saved form and successor",
    )
    return form.id


async def _check_model_memory[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    thread: ThreadMetadata,
    new_context: Callable[[], TContext],
    other_context: TContext,
) -> None:
    thread_id = thread.id
    turn, reader = str(uuid4()), str(uuid4())
    exchange = ModelHistory(
        items=[{"role": "user", "content": "Private synthetic input"}],
        response_id="synthetic_parent",
    )
    context = new_context()
    await store.begin_turn(thread_id, turn, context)
    await store.start_turn(thread_id, turn, context)
    await store.stage_model_exchange(thread_id, turn, exchange, context)
    _require(
        not (
            await peer.load_model_history(thread_id, turn, context, max_exchanges=None)
        ).items,
        "Staging an exchange must not publish it before the turn completes",
    )
    try:
        await peer.load_model_history(
            thread_id, turn, other_context, max_exchanges=None
        )
    except ConflictError, NotFoundError:
        pass
    else:
        raise AssertionError("Another user can read private model history")
    await store.finish_turn(thread_id, turn, TurnOutcome.COMPLETED, context)
    context = new_context()
    message = UserMessageItem(
        id=store.generate_item_id("message", thread, context),
        thread_id=thread_id,
        created_at=thread.created_at,
        content=[UserMessageTextContent(text="Save this message")],
        inference_options=InferenceOptions(),
    )
    await store.begin_turn(
        thread_id, reader, context, message=message, verified_attachments=()
    )
    admitted = await peer.load_thread_items(
        thread_id, None, 2, "asc", new_context(), include_hidden=False
    )
    _require(
        admitted.data == [message], "begin_turn must persist the accepted user message"
    )
    await store.start_turn(thread_id, reader, context)
    _require(
        await store.load_model_history(thread_id, reader, context, max_exchanges=1)
        == exchange,
        "A new turn must see the complete private exchange",
    )
    _require(
        await store.load_model_history(thread_id, reader, context, max_exchanges=0)
        == ModelHistory(response_id=exchange.response_id),
        "A pointer-only lookup must return the selected parent response ID",
    )
    reply = AssistantMessageItem(
        id=str(uuid4()),
        thread_id=thread_id,
        created_at=datetime.now(UTC),
        content=[AssistantMessageContent(text="Saved reply")],
    )
    final = ModelHistory(items=[{"role": "assistant", "content": "Saved reply"}])
    await store.commit_model_reply(thread_id, reader, reply, final, context)
    _require(
        await peer.load_turn_state(thread_id, reader, context) is TurnState.COMPLETED
        and await peer.load_item(thread_id, reply.id, context) == reply,
        "Publishing a final model reply must also settle its turn",
    )
    with _expect_superseded("require_running_turn after completion"):
        await peer.require_running_turn(thread_id, reader, new_context())
    completed = await peer.load_thread_items(
        thread_id, None, 2, "asc", new_context(), include_hidden=False
    )
    _require(
        completed.data == [message, reply],
        "A completed turn must retain its user message and reply",
    )
    successor = str(uuid4())
    context = new_context()
    await peer.begin_turn(thread_id, successor, context)
    await peer.start_turn(thread_id, successor, context)
    _require(
        await peer.load_model_history(thread_id, successor, context, max_exchanges=1)
        == final,
        "A published final reply must survive in the next turn's native history",
    )
    await peer.delete_thread_item(thread_id, reply.id, context, turn_id=successor)
    await peer.delete_thread_item(thread_id, message.id, context, turn_id=successor)
    await peer.finish_turn(thread_id, successor, TurnOutcome.COMPLETED, context)


async def _check_interruption[TContext](
    store: ThreadStore[TContext],
    peer: ThreadStore[TContext],
    thread_id: str,
    new_context: Callable[[], TContext],
    other: TContext,
) -> None:
    turn_id, key = str(uuid4()), str(uuid4())
    writer = new_context()
    await store.begin_turn(thread_id, turn_id, writer)
    claim = await store.start_turn(thread_id, turn_id, writer)
    _require(
        claim == ExecutionAttempt(turn_id, 0, turn_id),
        "A new run must start its own execution",
    )
    await store.require_running_turn(thread_id, turn_id, writer, starting_tool=True)
    receipt = await store.reserve_effect(thread_id, turn_id, key, writer)
    try:
        await peer.reserve_effect(thread_id, turn_id, key, new_context())
    except ConflictError:
        pass
    else:
        raise AssertionError("A second caller reserved the same action")
    try:
        await peer.execution_status(thread_id, turn_id, other)
    except NotFoundError:
        pass
    else:
        raise AssertionError("A different caller read a private execution")
    lost = await peer.interrupt_execution(thread_id, turn_id, new_context())
    _require(
        not lost.current
        and lost.state == TurnState.FAILED
        and lost.local_tool_starts == 1
        and lost.next_step == NextStep.VERIFY
        and lost.effects == (receipt,)
        and receipt.outcome == EffectOutcome.UNKNOWN,
        "Interruption must revoke ownership and preserve uncertain actions",
    )
    with _expect_superseded("require_current_turn after retirement"):
        await store.require_current_turn(thread_id, turn_id, writer)
    resolved = await store.resolve_effect(
        thread_id, turn_id, receipt.effect_id, new_context(), applied=True
    )
    status = await peer.execution_status(thread_id, turn_id, new_context())
    _require(
        resolved.outcome == EffectOutcome.APPLIED and status.effects == (resolved,),
        "Verifying a result must not lose its original receipt",
    )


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
        await _check_model_memory(
            store, peer, thread, new_context, fresh(other_context)
        )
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

        async with _expect_inactive(
            store, thread.id, new_context, "patch_thread", LockedStatus()
        ):
            await peer.patch_thread(
                thread.id, {"title": "Blocked"}, new_context(), require_active=True
            )
        async with _expect_inactive(
            store, thread.id, new_context, "begin_turn", ClosedStatus()
        ):
            await peer.begin_turn(thread.id, str(uuid4()), new_context())

        await _check_interruption(
            store, peer, thread.id, new_context, fresh(other_context)
        )
        older_turn, newer_turn = str(uuid4()), str(uuid4())
        older_context = new_context()
        await store.begin_turn(thread.id, older_turn, older_context)
        async with _expect_inactive(
            peer, thread.id, new_context, "start_turn", LockedStatus()
        ):
            await store.start_turn(thread.id, older_turn, older_context)
        with _expect_superseded("require_running_turn before start"):
            await store.require_running_turn(thread.id, older_turn, older_context)
        await store.start_turn(thread.id, older_turn, older_context)
        await store.require_current_turn(thread.id, older_turn, older_context)
        await peer.require_running_turn(thread.id, older_turn, new_context())
        with _expect_superseded("require_running_turn for another user"):
            await peer.require_running_turn(thread.id, older_turn, fresh(other_context))
        newer_context = new_context()
        await peer.begin_turn(thread.id, newer_turn, newer_context)
        await peer.require_current_turn(thread.id, newer_turn, newer_context)
        with _expect_superseded("require_current_turn"):
            await store.require_current_turn(thread.id, older_turn, older_context)
        with _expect_superseded("require_running_turn after replacement"):
            await store.require_running_turn(thread.id, older_turn, older_context)
        with _expect_superseded("patch_thread"):
            await store.patch_thread(
                thread.id, {"title": "Stale title"}, older_context, turn_id=older_turn
            )
        with _expect_superseded("start_turn"):
            await store.start_turn(thread.id, older_turn, older_context)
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

        item_ids = []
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
            item_ids.append(message.id)
        _require(len(set(item_ids)) == 3, "Item ID generation returned a duplicate")

        ascending = await peer.load_thread_items(
            thread.id, None, 3, "asc", new_context()
        )
        ascending_ids = [item.id for item in ascending.data]
        _require(
            ascending_ids == item_ids,
            "Pagination must preserve admission order for tied timestamps",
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
            *form_ids,
            app_note.id,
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
            old_turn = str(uuid4())
            writer_context = new_context()
            await peer.begin_turn(thread.id, old_turn, writer_context)
            await peer.start_turn(thread.id, old_turn, writer_context)
            await _check_retry(
                store,
                peer,
                new_context,
                thread.id,
                ascending_ids[0],
                stored_ids[1:],
            )
            _require(
                await peer.finish_turn(
                    thread.id, old_turn, TurnOutcome.COMPLETED, writer_context
                )
                is TurnState.SUPERSEDED,
                "A retry must fence the previous writer",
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

        async def claim(backend: ClientToolThreadStore[TContext], output: str):
            proposed = str(uuid4())
            _, _, invocation = await backend.claim_client_tool(
                thread.id, tool.id, output, new_context(), next_turn_id=proposed
            )
            return proposed, invocation, output

        async with _expect_inactive(
            store, thread.id, new_context, "claim_client_tool", LockedStatus()
        ):
            await claim(peer, "blocked")
        winner_id, claimed, output = await _race_claims(
            tool.type, claim(store, "one"), claim(peer, "two")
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
        completed = await peer.load_item(thread.id, tool.id, new_context())
        _require(
            completed
            == tool.model_copy(update={"status": "completed", "output": output}),
            "The winning client tool claim must be saved",
        )
        assert isinstance(completed, ClientToolCallItem)
        _, replayed, original = await peer.claim_client_tool(
            thread.id,
            tool.id,
            completed.output,
            new_context(),
            next_turn_id=str(uuid4()),
        )
        _require(
            replayed == completed and original == claimed,
            "Resubmitting an accepted callback must recover the original successor",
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
        explicitly_cancelled, pending = await register_tool()
        _require(
            await store.finish_turn(
                thread.id, pending.turn_id, TurnOutcome.COMPLETED, new_context()
            )
            is TurnState.WAITING,
            "An outstanding callback must keep the turn waiting",
        )
        await peer.cancel_client_tool_call(
            thread.id, explicitly_cancelled.id, new_context()
        )
        _require(
            await store.load_turn_state(thread.id, pending.turn_id, new_context())
            is TurnState.CANCELLED,
            "Cancelling the final input must retire the waiting turn",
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


async def check_approval_store[TContext](
    store: ApprovalThreadStore[TContext],
    context: TContext,
    *,
    other_context: TContext,
    peer: ApprovalThreadStore[TContext] | None = None,
    context_factory: Callable[[TContext], TContext] | None = None,
    check_thread_deletion: bool = True,
) -> None:
    """Exercise authorized approval receipts and exclusive execution across two connections.

    Use two caller identities and a disposable database, as for check_thread_store.
    The checkpoint is synthetic and the check makes no model calls.
    """
    fresh = _reuse_context if context_factory is None else context_factory
    new_context = partial(fresh, context)
    peer = store if peer is None else peer
    async with _disposable_thread(
        store, peer, new_context, check_thread_deletion=check_thread_deletion
    ) as thread:
        parent, review_id = str(uuid4()), str(uuid4())
        owner = new_context()
        await store.begin_turn(thread.id, parent, owner)
        await store.start_turn(thread.id, parent, owner)
        checkpoint = ApprovalCheckpoint(
            sdk_version=_AGENTS_SDK_VERSION,
            payload="opaque synthetic checkpoint",
            pending_review_ids=(review_id,),
            review_binding="0" * 64,
            delivery="streaming",
        )
        await store.pause_for_approval(thread.id, parent, checkpoint, owner)
        pending = await peer.execution_status(thread.id, parent, new_context())
        _require(
            pending.current
            and pending.wait is WaitReason.APPROVAL
            and pending.next_step is NextStep.ANSWER,
            "An active approval must be actionable",
        )
        _require(
            await peer.load_pending_checkpoint(thread.id, parent, new_context())
            == checkpoint,
            "The pending checkpoint must survive a read on another connection",
        )
        try:
            await peer.load_pending_checkpoint(thread.id, parent, fresh(other_context))
        except NotFoundError:
            pass
        else:
            raise AssertionError("Another owner can read the pending checkpoint")
        _require(
            await peer.load_pending_approval(thread.id, parent, new_context())
            == (review_id,),
            "The pending review must be available on an independent connection",
        )
        try:
            await peer.claim_approval(
                thread.id,
                parent,
                {review_id: True},
                fresh(other_context),
                expected_checkpoint=checkpoint,
                next_turn_id=str(uuid4()),
            )
        except NotFoundError:
            pass
        else:
            raise AssertionError("Another owner can claim the approval")
        try:
            await peer.claim_approval(
                thread.id,
                parent,
                {},
                new_context(),
                expected_checkpoint=checkpoint,
                next_turn_id=str(uuid4()),
            )
        except InvalidOperationError:
            pass
        else:
            raise AssertionError("Missing decisions must leave the approval unclaimed")

        # The outstanding review can change while the server checks the SDK
        # state. A replay-only claim cannot create a receipt, either.
        for stale in (None, checkpoint.model_copy(update={"payload": "changed"})):
            try:
                await peer.claim_approval(
                    thread.id,
                    parent,
                    {review_id: True},
                    new_context(),
                    expected_checkpoint=stale,
                    next_turn_id=str(uuid4()),
                )
            except ConflictError:
                pass
            else:
                raise AssertionError("An unverified checkpoint was claimed")

        async def claim(backend: ApprovalThreadStore[TContext], decision: bool):
            return await backend.claim_approval(
                thread.id,
                parent,
                {review_id: decision},
                new_context(),
                expected_checkpoint=checkpoint,
                next_turn_id=str(uuid4()),
            )

        async with _expect_inactive(
            store, thread.id, new_context, "claim_approval", ClosedStatus()
        ):
            await claim(peer, True)
        first, duplicate = await asyncio.gather(claim(store, True), claim(peer, True))
        _require(
            first == duplicate
            and first.parent_turn_id == parent
            and first.state is TurnState.ACCEPTED,
            "Concurrent identical approvals must share a single accepted successor",
        )
        try:
            await peer.load_pending_checkpoint(thread.id, parent, new_context())
        except ConflictError:
            pass
        else:
            raise AssertionError("A claimed approval is still available for review")
        try:
            await claim(peer, False)
        except ConflictError:
            pass
        else:
            raise AssertionError("A conflicting decision changed an accepted approval")
        try:
            await peer.load_accepted_approval(
                thread.id, first.turn_id, fresh(other_context)
            )
        except NotFoundError:
            pass
        else:
            raise AssertionError(
                "Another owner can read the private approval checkpoint"
            )
        previous = await peer.execution_status(thread.id, parent, new_context())
        successor = await peer.execution_status(thread.id, first.turn_id, new_context())
        _require(
            not previous.current
            and previous.wait is None
            and successor.current
            and successor.execution_id == previous.execution_id
            and successor.revision == previous.revision + 1,
            "Claims must preserve execution identity and retire the previous wait",
        )
        accepted = await peer.load_accepted_approval(
            thread.id, first.turn_id, new_context()
        )
        _require(
            accepted.parent_turn_id == parent
            and accepted.checkpoint == checkpoint
            and accepted.decisions == {review_id: True},
            "The accepted successor must restore the exact checkpoint and decisions",
        )
        starts = await asyncio.gather(
            store.start_turn(thread.id, first.turn_id, new_context()),
            peer.start_turn(thread.id, first.turn_id, new_context()),
            return_exceptions=True,
        )
        _require(
            starts.count(ExecutionAttempt(parent, 1, first.turn_id)) == 1
            and sum(isinstance(outcome, ConflictError) for outcome in starts) == 1,
            "Only one worker may start an approved successor",
        )
        await peer.finish_turn(
            thread.id, first.turn_id, TurnOutcome.COMPLETED, new_context()
        )
        replay = await claim(store, True)
        _require(
            replay.turn_id == first.turn_id and replay.state is TurnState.COMPLETED,
            "Approval redelivery after completion must report the same completed successor",
        )


async def check_widget_store[TContext](
    store: ThreadStore[TContext],
    context: TContext,
    *,
    other_context: TContext,
    peer: ThreadStore[TContext] | None = None,
    context_factory: Callable[[TContext], TContext] | None = None,
    check_thread_deletion: bool = True,
) -> None:
    """Check scoped widget reads and atomic replacements against a disposable store."""
    peer = peer if peer is not None else store
    fresh = _reuse_context if context_factory is None else context_factory
    new_context = partial(fresh, context)
    async with _disposable_thread(
        store, peer, new_context, check_thread_deletion=check_thread_deletion
    ) as thread:
        writer = new_context()
        widget = WidgetItem(
            id=store.generate_item_id("message", thread, writer),
            thread_id=thread.id,
            created_at=thread.created_at,
            widget=Card(children=[Text(value="Draft")]).build(),
        )
        await store.add_thread_item(thread.id, widget, writer)
        original, revision = await peer.load_widget_for_action(
            thread.id, widget.id, new_context()
        )
        _require(original == widget, "A widget read must return its saved value")
        try:
            await peer.load_widget_for_action(
                thread.id, widget.id, fresh(other_context)
            )
        except NotFoundError:
            pass
        else:
            raise AssertionError("A widget must be inaccessible to another owner")

        results = await asyncio.gather(
            *(
                backend.replace_widget_if_current(
                    thread.id,
                    widget.id,
                    Card(children=[Text(value=label)]).build(),
                    new_context(),
                    expected_revision=revision,
                )
                for backend, label in ((store, "First"), (peer, "Second"))
            ),
            return_exceptions=True,
        )
        winners = [result for result in results if isinstance(result, tuple)]
        _require(
            len(winners) == 1
            and sum(isinstance(result, ConflictError) for result in results) == 1,
            "Only one replacement may use a widget revision",
        )
        updated, next_revision = winners[0]
        _require(
            next_revision != revision
            and updated.id == widget.id
            and updated.created_at == widget.created_at
            and await peer.load_widget_for_action(thread.id, widget.id, new_context())
            == winners[0],
            "A winning replacement must preserve the item and publish a fresh revision",
        )
