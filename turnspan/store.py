import uuid
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from agents.run_input_queue import RemoteRunInputQueue

from .errors import (
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    ThreadInactiveError,
    UnsupportedOperationError,
)
from .execution import (
    EffectReceipt,
    ExecutionAttempt,
    ExecutionStatus,
    OperationBinding,
    OperationReceipt,
)
from .memory import ModelHistory
from .models import (
    AssistantMessageItem,
    ClientToolCallItem,
    Page,
    StructuredInputItem,
    ThreadItem,
    ThreadMetadata,
    ThreadStatus,
    UserMessageItem,
    WidgetItem,
)
from .operations import StructuredInputSubmission
from .turns import (
    ApprovalCheckpoint,
    ApprovalTurn,
    ClientToolInvocation,
    TurnOutcome,
    TurnState,
)

if TYPE_CHECKING:
    from .attachments import ReadyAttachment
    from .widget_models import WidgetRoot

StoreItemType = Literal[
    "thread",
    "message",
    "tool_call",
    "task",
    "workflow",
    "attachment",
    "sdk_hidden_context",
]


_ID_PREFIXES: dict[StoreItemType, str] = {
    "thread": "thr",
    "message": "msg",
    "tool_call": "tc",
    "workflow": "wf",
    "task": "tsk",
    "attachment": "atc",
    "sdk_hidden_context": "shcx",
}


def default_generate_id(item_type: StoreItemType) -> str:
    prefix = _ID_PREFIXES[item_type]
    return f"{prefix}_{uuid.uuid4().hex}"


HIDDEN_ITEM_TYPES = ("hidden_context_item", "sdk_hidden_context")


@dataclass(frozen=True, slots=True, repr=False)
class RetryTarget:
    """One caller-scoped message and the store revision used for a retry."""

    message: UserMessageItem
    revision: str


type PendingTurnItem = ClientToolCallItem | StructuredInputItem
type ClientToolCallbackStatus = Literal["pending", "completed", "cancelled"]


class ThreadPatch(TypedDict, total=False):
    """Explicit changes to thread display fields or individual metadata keys."""

    title: str | None
    status: ThreadStatus
    allowed_image_domains: list[str] | None
    metadata_set: dict[str, Any]
    metadata_delete: tuple[str, ...]


def apply_thread_patch(thread: ThreadMetadata, patch: ThreadPatch) -> ThreadMetadata:
    """Build an updated snapshot from a store's current thread and a patch."""
    fields = {
        key: value
        for key, value in patch.items()
        if key in ("title", "status", "allowed_image_domains")
    }
    metadata = {
        key: value
        for key, value in thread.metadata.items()
        if key not in patch.get("metadata_delete", ())
    }
    metadata.update(patch.get("metadata_set", {}))
    return thread.model_copy(update={**fields, "metadata": metadata})


def validate_pending_claim(
    current: ThreadItem,
    expected: PendingTurnItem,
    replacement: PendingTurnItem,
) -> None:
    """Validate a claim against the current state inside a store transaction."""
    if (
        replacement.id != expected.id
        or replacement.thread_id != expected.thread_id
        or replacement.created_at != expected.created_at
        or replacement.type != expected.type
        or replacement.status == "pending"
    ):
        raise ValueError("A pending claim must complete the same thread item")
    if current != expected or expected.status != "pending":
        raise ConflictError(
            "The thread item is no longer pending in the expected state"
        )
    if isinstance(expected, ClientToolCallItem) and (
        not isinstance(replacement, ClientToolCallItem)
        or replacement.status != "completed"
        or replacement.name != expected.name
        or replacement.arguments != expected.arguments
    ):
        raise ValueError("A client tool claim may only complete the item with output")


def validate_client_tool_registration(
    thread_id: str, item: ClientToolCallItem, invocation: ClientToolInvocation
) -> None:
    """Validate correspondence before saving a public item and private invocation."""
    if (
        item.thread_id != thread_id
        or invocation.thread_id != thread_id
        or invocation.item_id != item.id
    ):
        raise ValueError(
            "The client tool item and invocation must identify the same thread item"
        )
    if (
        item.status != "pending"
        or item.output is not None
        or invocation.continuation_turn_id is not None
    ):
        raise ValueError("A new client tool call must be pending")


def require_active_thread(thread: ThreadMetadata) -> ThreadMetadata:
    """Check the caller's authorized thread before admitting new work."""
    if thread.status.type != "active":
        raise ThreadInactiveError("The thread is locked or closed.")
    return thread


class LiveInputStore[TContext = Any](ABC):
    """Optional turn-scoped input queues for SDK steering."""

    @abstractmethod
    def live_input_queue(
        self, thread_id: str, turn_id: str, context: TContext, *, producer: bool
    ) -> RemoteRunInputQueue:
        """Open a fresh SDK queue handle scoped to this caller and turn.

        Isolate keys per caller, thread and turn. For producer writes, check
        active thread and running ownership in the same transaction as the
        SDK compare-and-swap. Consumers must also be able to settle after
        cancellation. Remove the private queue when deleting the thread.
        """
        ...


class ThreadStore[TContext = Any](ABC):
    """Persist threads and their items, with access scoped by the request context.

    Use `require_active_thread` inside transactions that accept new turns,
    retries, form answers, approvals or browser tool results, start accepted
    work, replace a widget outside a turn or delete a thread. A repeat claim
    can read an existing receipt without accepting new work. A running turn
    can still finish and an authorized app can change the status.

    When a turn loses ownership, raise `TurnSupersededError` from ownership
    checks and turn-scoped writes. This lets an in-flight stream stop cleanly.
    Use `ConflictError` for other conflicts such as a duplicate start.
    `finish_turn` returns the recorded disposition even after supersession.
    """

    def generate_thread_id(self, context: TContext) -> str:
        """Return a new identifier for a thread. Override this method to customize thread ID generation."""

        return default_generate_id("thread")

    def generate_item_id(
        self, item_type: StoreItemType, thread: ThreadMetadata, context: TContext
    ) -> str:
        """Return a new identifier for a thread item. Override this method to customize item ID generation."""

        return default_generate_id(item_type)

    @abstractmethod
    async def load_model_history(
        self,
        thread_id: str,
        turn_id: str,
        context: TContext,
        *,
        max_exchanges: int | None,
    ) -> ModelHistory:
        """Read the committed parent exchanges for this scoped running turn.

        A zero limit returns only the last stored Responses ID. A retry and its
        continuations see the selected message's original predecessor. Apply
        the branch boundary before history resets or exchange limits.
        """
        raise UnsupportedOperationError("Native model history is unavailable.")

    @abstractmethod
    async def stage_model_exchange(
        self, thread_id: str, turn_id: str, exchange: ModelHistory, context: TContext
    ) -> None:
        """Stage a complete exchange for the current running turn.

        Publish it atomically with successful completion. Discard staged data
        on cancellation, failure or supersession. Delete it with its thread.
        """
        raise UnsupportedOperationError("Native model history is unavailable.")

    @abstractmethod
    async def commit_model_reply(
        self,
        thread_id: str,
        turn_id: str,
        item: AssistantMessageItem,
        exchange: ModelHistory,
        context: TContext,
    ) -> None:
        """Atomically persist a completed native reply and its private model exchange.

        Require the scoped current running turn. Always complete that turn in the
        same transaction, including a run requested by a widget action.
        """
        raise UnsupportedOperationError("Atomic native replies are unavailable.")

    @abstractmethod
    async def load_thread(self, thread_id: str, context: TContext) -> ThreadMetadata:
        """Load thread metadata or raise `NotFoundError` if it is unavailable."""
        pass

    async def load_widget_for_action(
        self, thread_id: str, item_id: str, context: TContext
    ) -> tuple[WidgetItem, str | None]:
        """Read a scoped widget and its revision together for an action."""
        raise UnsupportedOperationError("Widget actions with a sender are unavailable.")

    async def replace_widget_if_current(
        self,
        thread_id: str,
        item_id: str,
        widget: WidgetRoot,
        context: TContext,
        *,
        expected_revision: str | None,
        turn_id: str | None = None,
    ) -> tuple[WidgetItem, str]:
        """Save a new widget root only if its revision and optional turn still match."""
        raise UnsupportedOperationError("Durable widget replacements are unavailable.")

    async def load_operation(
        self, binding: OperationBinding, context: TContext
    ) -> OperationReceipt | None:
        """Look up the caller's receipt before preparing a keyed operation.

        Return None when unseen. Raise ConflictError for a different payload.
        Only stores supporting operation keys need implement this lookup.
        """
        raise UnsupportedOperationError("Operation keys are unavailable.")

    @abstractmethod
    async def begin_turn(
        self,
        thread_id: str,
        turn_id: str,
        context: TContext,
        *,
        message: UserMessageItem | None = None,
        create_thread: ThreadMetadata | None = None,
        verified_attachments: tuple[ReadyAttachment, ...] = (),
        binding: OperationBinding | None = None,
    ) -> OperationReceipt | None:
        """Atomically accept a new current turn and cancel pending callbacks.

        For a keyed operation, recheck the caller's key before any mutation.
        On a match return the prior receipt. Reject a changed payload with
        ConflictError. Otherwise save the binding with the turn and return None.

        Save the optional new thread, user message, and attachment bindings in
        the same transaction. Bind each verified record to its message attachment.
        Preserve the previous turn's disposition and reject reused turn IDs.
        """
        pass

    @abstractmethod
    async def start_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionAttempt:
        """Claim the current accepted turn once and return its execution identity.

        Raise `TurnSupersededError` for a stale owner and `ConflictError`
        for a current turn that has already started. Raise `ThreadInactiveError`
        for an accepted turn in a locked or closed thread without consuming it.
        """
        pass

    @abstractmethod
    async def require_current_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> None:
        """Raise `TurnSupersededError` when this turn no longer owns the thread."""
        pass

    @abstractmethod
    async def require_running_turn(
        self,
        thread_id: str,
        turn_id: str,
        context: TContext,
        *,
        starting_tool: bool = False,
    ) -> None:
        """Check scoped ownership and running state. If starting_tool is true,
        atomically count a local tool dispatch authorization on that attempt.
        The counter cannot prove that the tool began or performed an action.

        Raise `TurnSupersededError` unless this turn is authorized to start
        more work. A current but settled turn may still deliver its last event.
        """
        pass

    @abstractmethod
    async def reserve_effect(
        self, thread_id: str, turn_id: str, key: str, context: TContext
    ) -> EffectReceipt:
        """Before dispatch, require a running owner and reserve a caller/thread key.

        Atomically record an UNKNOWN outcome and a fresh opaque effect ID.
        Reject key reuse even after interruption, replacement or completion.
        """
        ...

    @abstractmethod
    async def resolve_effect(
        self,
        thread_id: str,
        turn_id: str,
        effect_id: str,
        context: TContext,
        *,
        applied: bool,
    ) -> EffectReceipt:
        """Record verified evidence for one reservation, even after ownership loss.

        Identical confirmation is idempotent. Conflicting evidence must fail.
        Never release the key or start work here.
        """
        ...

    @abstractmethod
    async def execution_status(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionStatus:
        """Read state, ownership and active wait in one scoped snapshot.

        Use the first turn ID as execution_id. Inherit it and increment revision
        when claiming a current form, approval or tool result. An older form
        submitted after completion starts a new execution.
        """
        ...

    @abstractmethod
    async def interrupt_execution(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionStatus:
        """Fail only this caller's current running attempt and preserve its receipts.

        Revoke delivery ownership, release staged writes and cancel pending
        callbacks in the same transaction.
        Reject a changed owner or a settled attempt with ConflictError.
        """
        ...

    @abstractmethod
    async def load_turn_state(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> TurnState:
        """Read a scoped turn's state, including after ownership changes."""
        pass

    @abstractmethod
    async def finish_turn(
        self, thread_id: str, turn_id: str, outcome: TurnOutcome, context: TContext
    ) -> TurnState:
        """Finish the current running turn and return its recorded disposition.

        Cancellation before start records abandonment. Previously finalized and
        superseded turns keep their state even when their producers finish later.
        A completed turn with persisted pending input waits. A current turn
        that stops without waiting cancels its pending callback. Reject an
        explicit wait without a saved input using `ConflictError`.
        """
        pass

    @abstractmethod
    async def patch_thread(
        self,
        thread_id: str,
        patch: ThreadPatch,
        context: TContext,
        *,
        turn_id: str | None = None,
        require_active: bool = False,
    ) -> ThreadMetadata:
        """Atomically apply a patch to the latest stored thread and return the result.

        For a browser rename, require_active is true. Reject locked or closed
        threads with ConflictError inside the same transaction.
        Omitted display fields are left alone. Delete metadata keys before applying
        `metadata_set`. Raise `NotFoundError` for an unavailable thread.
        When `turn_id` is given, verify ownership within the write transaction.
        """
        pass

    @abstractmethod
    async def load_thread_items(
        self,
        thread_id: str,
        after: str | None,
        limit: int,
        order: str,
        context: TContext,
        *,
        include_hidden: bool = True,
    ) -> Page[ThreadItem]:
        """Load up to `limit` items in admission order, starting after `after`.

        Assign an immutable position when the item is first inserted. Record
        the model predecessor in that same transaction for user messages.
        Use this order for retries too. Accept `"asc"`
        for oldest first and `"desc"` for newest first. If more items exist,
        set `has_more=True` and return a cursor in `Page.after` for the next page.
        When `include_hidden=False`, exclude `HIDDEN_ITEM_TYPES` and pending
        client tool items whose callback is no longer pending or was never
        registered before applying the cursor and limit. Derive pagination
        metadata from the visible rows.
        """
        pass

    @abstractmethod
    async def load_threads(
        self,
        limit: int,
        after: str | None,
        order: str,
        context: TContext,
    ) -> Page[ThreadMetadata]:
        """Load up to `limit` threads in creation order, starting after `after`.

        Use a stable order for threads with the same timestamp. Accept `"asc"`
        for oldest first and `"desc"` for newest first. If more threads exist,
        set `has_more=True` and return a cursor in `Page.after` for the next page.
        """
        pass

    @abstractmethod
    async def add_thread_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Persist a newly created thread item.

        Use `register_client_tool_call` to persist client tool items. Reject
        reused callback IDs, including IDs whose items were removed, with
        `ConflictError`. A new user message atomically cancels a pending callback.
        Verify `turn_id` ownership within the insertion transaction.
        """
        pass

    @abstractmethod
    async def save_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Upsert a thread item by id.

        For client tools, use `register_client_tool_call` for registration and
        `claim_client_tool` for completion. Reject direct writes to those
        items and their reserved IDs. A first insertion of a user message
        has the same cancellation semantics as `add_thread_item`.
        When `turn_id` is given, verify ownership within the write transaction.
        """
        pass

    async def claim_pending_item(
        self,
        thread_id: str,
        expected: StructuredInputItem,
        replacement: StructuredInputItem,
        context: TContext,
        *,
        next_turn_id: str | None = None,
        submission: StructuredInputSubmission | None = None,
    ) -> str | None:
        """Atomically complete the pending form if it still matches `expected`.

        Record which turn issued a form. If a different turn is ACCEPTED,
        RUNNING or WAITING, reject the claim in the same transaction and leave the form
        pending. A form with no recorded owner can be claimed when the thread
        is idle. Save the original `submission` and accept the supplied
        `next_turn_id` in the same transaction. Return that ID on success.

        An identical replay returns the saved successor, even if `expected`
        is already answered or skipped. Raise `ConflictError` on a different
        submission, including changes that yield the same displayed answer.
        Return `None` only for a claim without a successor. When that claim
        answers the last input of the current waiting turn, complete the turn
        and publish any retry in the same transaction.
        """
        raise UnsupportedOperationError("Pending input is unavailable.")

    async def load_retry_target(
        self, thread_id: str, item_id: str, context: TContext
    ) -> RetryTarget:
        """Read the selected user message without changing the thread.

        Check the caller and any bound attachments. Capture an opaque revision
        covering the selected message, attachment versions and current branch.
        Raise NotFoundError for unavailable data and ConflictError for a
        non-message target. Stores without retries may omit both operations.
        """
        raise UnsupportedOperationError("Retry is unavailable.")

    async def begin_retry(
        self, thread_id: str, turn_id: str, context: TContext, *, target: RetryTarget
    ) -> None:
        """Accept a retry only if the caller and revision still match.

        Recheck the scoped message, attachment bindings and branch in the write
        transaction. Reject stale targets with ConflictError and inaccessible
        records with NotFoundError, leaving the thread unchanged. On success,
        atomically fence the old turn, cancel pending callbacks and stage a
        replacement branch. Preserve the current transcript and model history
        until the replacement completes. Carry the candidate through approval,
        form and browser waits. Publish both histories in the same completion
        transaction. Discard provisional items and exchanges on abandonment,
        cancellation, failure or supersession. Never reopen cancelled callbacks.
        """
        raise UnsupportedOperationError("Retry is unavailable.")

    @abstractmethod
    async def load_item(
        self, thread_id: str, item_id: str, context: TContext
    ) -> ThreadItem:
        """Load an item in the given thread or raise `NotFoundError`."""
        pass

    async def require_feedback_targets(
        self, thread_id: str, item_ids: tuple[str, ...], context: TContext
    ) -> None:
        """Require a readable thread and browser-visible items within it.

        Stores with additional browser visibility rules must apply them here too.
        Stores may perform the scoped lookups in a batch.
        """
        await self.load_thread(thread_id, context)
        for item_id in dict.fromkeys(item_ids):
            item = await self.load_item(thread_id, item_id, context)
            if item.type in HIDDEN_ITEM_TYPES:
                raise NotFoundError("Feedback target is unavailable.")
            if isinstance(item, ClientToolCallItem) and item.status == "pending":
                if not isinstance(self, ClientToolThreadStore) or (
                    await self.load_client_tool_status(thread_id, item_id, context)
                    != "pending"
                ):
                    raise NotFoundError("Feedback target is unavailable.")

    async def delete_thread(self, thread_id: str, context: TContext) -> None:
        """Delete a thread and its records, if caller-initiated deletion is supported."""
        raise UnsupportedOperationError("Thread deletion is unavailable.")

    @abstractmethod
    async def delete_thread_item(
        self,
        thread_id: str,
        item_id: str,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Delete an item and atomically cancel its pending callback.

        Removing the last pending form or callback cancels its waiting owner
        and discards any provisional retry branch in the same transaction.
        When `turn_id` is given, verify ownership within the write transaction.
        """
        pass

    async def delete_thread_items(
        self,
        thread_id: str,
        item_ids: tuple[str, ...],
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Delete a batch with the same ownership and callback rules as one item.

        An item already absent from this thread requires no deletion. A browser
        can receive an item's partial output before the store records it.
        The default deletes sequentially. Override with a single transaction
        to retract all rejected output atomically if a write fails.
        """
        for item_id in item_ids:
            await self.delete_thread_item(thread_id, item_id, context, turn_id=turn_id)


class ClientToolThreadStore[TContext = Any](ThreadStore[TContext]):
    """Thread store that owns browser tool callbacks and their private state."""

    @abstractmethod
    async def claim_client_tool(
        self,
        thread_id: str,
        item_id: str,
        output: Any,
        context: TContext,
        *,
        next_turn_id: str,
    ) -> tuple[ThreadMetadata, ClientToolCallItem, ClientToolInvocation]:
        """Find and claim the exact pending callback in a single transaction.

        Scope the thread and item to the caller. Save the completed item and
        accepted successor together and return their execution context. An identical
        result returns the original invocation and its continuation_turn_id,
        including after restart. A different result conflicts. A lost response
        leaves an accepted successor available to start exactly once.
        """
        pass

    @abstractmethod
    async def register_client_tool_call(
        self,
        thread_id: str,
        item: ClientToolCallItem,
        invocation: ClientToolInvocation,
        context: TContext,
    ) -> None:
        """Atomically save a browser item and its matching private invocation.

        Require the invocation's turn to be current and running. The thread can
        have one pending callback. Reserved callback IDs remain reserved after
        completion, cancellation, and display item deletion.
        """
        pass

    @abstractmethod
    async def load_client_tool_invocation(
        self, thread_id: str, item_id: str, context: TContext
    ) -> ClientToolInvocation:
        """Read a scoped private invocation and its continuation turn, if claimed.

        Raise `NotFoundError` for an unavailable or unregistered callback.
        """
        pass

    @abstractmethod
    async def load_client_tool_status(
        self, thread_id: str, item_id: str, context: TContext
    ) -> ClientToolCallbackStatus:
        """Read a scoped callback's lifecycle, including after item deletion.

        Raise `NotFoundError` for an unavailable or unregistered callback.
        """
        pass

    @abstractmethod
    async def cancel_client_tool_call(
        self,
        thread_id: str,
        item_id: str,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Atomically cancel one pending callback. Closed or unknown IDs have no effect.

        Cancel its waiting owner and discard any retry if this was its last
        pending input. Keep a running turn under its producer's control.
        When `turn_id` is given, verify ownership within the write transaction.
        """
        pass


def validate_approval_decisions(
    checkpoint: ApprovalCheckpoint, decisions: Mapping[str, bool]
) -> None:
    """Require precisely one boolean decision for every pending review ID."""
    if decisions.keys() != set(checkpoint.pending_review_ids) or any(
        type(decision) is not bool for decision in decisions.values()
    ):
        raise InvalidOperationError(
            "Provide exactly one boolean decision for each pending review ID."
        )


@dataclass(frozen=True, slots=True)
class ApprovalReceipt:
    """The durable result of a review submission, without private run state."""

    parent_turn_id: str
    turn_id: str
    state: TurnState


class ApprovalThreadStore[TContext = Any](ThreadStore[TContext]):
    """Thread store that persists private checkpoints and admits approval turns."""

    @abstractmethod
    async def pause_for_approval(
        self,
        thread_id: str,
        turn_id: str,
        checkpoint: ApprovalCheckpoint,
        context: TContext,
    ) -> None:
        """Atomically save a private checkpoint and mark the running turn waiting.

        Require the scoped turn to be current and running, with no pending form
        or browser callback belonging to it.
        """
        pass

    @abstractmethod
    async def load_pending_checkpoint(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ApprovalCheckpoint:
        """Read the private checkpoint of the current waiting turn in scope.

        Raise `NotFoundError` for an unavailable thread and `ConflictError` if
        the expected approval is unavailable. Keep the SDK payload private.
        """
        pass

    async def load_pending_approval(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> tuple[str, ...]:
        """Read just the review IDs of the current waiting turn in scope."""
        checkpoint = await self.load_pending_checkpoint(thread_id, turn_id, context)
        return checkpoint.pending_review_ids

    @abstractmethod
    async def claim_approval(
        self,
        thread_id: str,
        turn_id: str,
        decisions: Mapping[str, bool],
        context: TContext,
        *,
        next_turn_id: str,
        expected_checkpoint: ApprovalCheckpoint | None,
    ) -> ApprovalReceipt:
        """Consume the exact approval and persist its executable successor.

        A repeat with the same decisions returns the original receipt and its
        current state. Reject another set of decisions. Validate the scope,
        predecessor and successor inside the transaction. For a new receipt,
        require an exact match to the verified expected_checkpoint. None
        permits only replay of a previously recorded decision. Raise ConflictError
        on a missing or stale match without consuming the approval.
        """
        pass

    @abstractmethod
    async def load_accepted_approval(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ApprovalTurn:
        """Read the private input of a current, accepted approval successor.

        Read before `start_turn`, which remains the exclusive execution claim.
        """
        pass


def _require_approval_store[TContext](
    store: ThreadStore[TContext],
) -> ApprovalThreadStore[TContext]:
    if not isinstance(store, ApprovalThreadStore):
        raise UnsupportedOperationError(
            "Tool approvals require an ApprovalThreadStore."
        )
    return store
