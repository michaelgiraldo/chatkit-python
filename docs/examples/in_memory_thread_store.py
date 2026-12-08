from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from chatkit.attachments import (
    AttachmentRecord,
    AttachmentRecordStore,
    DeletingAttachment,
    PendingAttachment,
    ReadyAttachment,
    bind_attachment,
)
from chatkit.models import (
    ClientToolCallItem,
    Page,
    StructuredInputItem,
    ThreadItem,
    ThreadMetadata,
    UserMessageItem,
)
from chatkit.store import (
    HIDDEN_ITEM_TYPES,
    ApprovalThreadStore,
    ClientToolCallbackStatus,
    ClientToolThreadStore,
    ConflictError,
    NotFoundError,
    PendingTurnItem,
    ThreadPatch,
    TurnSupersededError,
    apply_thread_patch,
    validate_approval_decisions,
    validate_client_tool_registration,
    validate_pending_claim,
)
from chatkit.turns import (
    ApprovalCheckpoint,
    ClientToolInvocation,
    TurnOutcome,
    TurnState,
    finish_turn_state,
)

type Context = dict[str, object]


@dataclass
class _ClientToolCallback:
    invocation: ClientToolInvocation
    status: ClientToolCallbackStatus = "pending"


class InMemoryThreadStore(
    ClientToolThreadStore[Context],
    ApprovalThreadStore[Context],
    AttachmentRecordStore[Context],
):
    """Store threads and items on one local development event loop.

    Mutations run without awaiting so that each one is atomic on that loop.
    """

    def __init__(self):
        self._attachment_records: dict[str, AttachmentRecord] = {}
        self.threads: dict[str, ThreadMetadata] = {}
        self.items: dict[str, dict[str, ThreadItem]] = {}
        self._callbacks: dict[str, dict[str, _ClientToolCallback]] = {}
        self._approvals: dict[str, ApprovalCheckpoint] = {}
        self._turns: dict[str, dict[str, TurnState]] = {}
        self._current_turns: dict[str, str] = {}
        self._current_forms: dict[str, set[str]] = {}

    async def load_thread(self, thread_id: str, context: Context) -> ThreadMetadata:
        if thread_id not in self.threads:
            raise NotFoundError(f"Thread {thread_id} not found")
        return self.threads[thread_id].model_copy(deep=True)

    async def create_attachment_record(
        self, record: PendingAttachment | ReadyAttachment, context: Context
    ) -> None:
        key = record.attachment.id
        if key in self._attachment_records:
            raise ConflictError("The attachment ID is already reserved.")
        self._attachment_records[key] = record.model_copy(deep=True)

    def _load_attachment_record(self, attachment_id: str) -> AttachmentRecord:
        record = self._attachment_records.get(attachment_id)
        if record is None:
            raise NotFoundError("Attachment is unavailable.")
        return record

    async def load_attachment_record(
        self, attachment_id: str, context: Context
    ) -> AttachmentRecord:
        return self._load_attachment_record(attachment_id).model_copy(deep=True)

    async def begin_attachment_deletion(
        self, attachment_id: str, context: Context
    ) -> DeletingAttachment:
        record = self._load_attachment_record(attachment_id)
        if isinstance(record, DeletingAttachment):
            return record.model_copy(deep=True)
        claim = DeletingAttachment(attachment=record.attachment, claim_id=uuid4().hex)
        self._attachment_records[attachment_id] = claim
        return claim.model_copy(deep=True)

    async def finish_attachment_deletion(
        self, attachment_id: str, claim_id: str, context: Context
    ) -> None:
        record = self._attachment_records.get(attachment_id)
        if isinstance(record, DeletingAttachment) and record.claim_id == claim_id:
            del self._attachment_records[attachment_id]

    async def begin_turn(
        self,
        thread_id: str,
        turn_id: str,
        context: Context,
        *,
        message: UserMessageItem | None = None,
        create_thread: ThreadMetadata | None = None,
        verified_attachments: tuple[ReadyAttachment, ...] = (),
    ) -> None:
        self._require_new_turn(thread_id, turn_id)
        if create_thread is None:
            self._require_thread(thread_id)
        else:
            if create_thread.id != thread_id:
                raise ValueError("New thread must use the requested thread ID")
            if thread_id in self.threads:
                raise ConflictError("The thread already exists")
            create_thread = create_thread.model_copy(deep=True)
        attachments = message.attachments if message is not None else ()
        bindings = {
            attachment.id: bind_attachment(
                self._load_attachment_record(attachment.id),
                verified,
                attachment,
                thread_id,
            ).model_copy(deep=True)
            for attachment, verified in zip(
                attachments, verified_attachments, strict=True
            )
        }
        if message is not None:
            if message.thread_id != thread_id:
                raise ValueError("Item must belong to the requested thread")
            self._insert_item(thread_id, message)
        if create_thread is not None:
            self.threads[thread_id] = create_thread
        self._replace_current_turn(thread_id, turn_id)
        self._attachment_records.update(bindings)

    def _require_new_turn(self, thread_id: str, turn_id: str) -> None:
        if turn_id in self._turns.get(thread_id, {}):
            raise ConflictError("The turn ID is already reserved")

    def _replace_current_turn(
        self, thread_id: str, turn_id: str, *, continuing: bool = False
    ) -> None:
        turns = self._turns.setdefault(thread_id, {})
        previous = self._current_turns.get(thread_id)
        if previous is not None and turns[previous] in (
            TurnState.ACCEPTED,
            TurnState.RUNNING,
            TurnState.WAITING,
        ):
            turns[previous] = TurnState.WAITING if continuing else TurnState.SUPERSEDED
        self._cancel_pending_callbacks(thread_id)
        self._approvals.pop(thread_id, None)
        self._current_forms.pop(thread_id, None)
        turns[turn_id] = TurnState.ACCEPTED
        self._current_turns[thread_id] = turn_id

    def _require_current_turn(self, thread_id: str, turn_id: str) -> TurnState:
        if self._current_turns.get(thread_id) != turn_id:
            raise TurnSupersededError("The turn no longer owns this thread")
        return self._turns[thread_id][turn_id]

    def _require_running_turn(self, thread_id: str, turn_id: str | None) -> None:
        if (
            turn_id is not None
            and self._require_current_turn(thread_id, turn_id) != TurnState.RUNNING
        ):
            raise ConflictError("Only a running turn can change the thread")

    async def start_turn(self, thread_id: str, turn_id: str, context: Context) -> None:
        if self._require_current_turn(thread_id, turn_id) != TurnState.ACCEPTED:
            raise ConflictError("Only an accepted turn can start")
        self._turns[thread_id][turn_id] = TurnState.RUNNING

    async def require_current_turn(
        self, thread_id: str, turn_id: str, context: Context
    ) -> None:
        self._require_current_turn(thread_id, turn_id)

    async def load_turn_state(
        self, thread_id: str, turn_id: str, context: Context
    ) -> TurnState:
        state = self._turns.get(thread_id, {}).get(turn_id)
        if state is None:
            raise NotFoundError("Turn not found")
        return state

    async def finish_turn(
        self, thread_id: str, turn_id: str, outcome: TurnOutcome, context: Context
    ) -> TurnState:
        turns = self._turns.get(thread_id, {})
        state = turns.get(turn_id)
        if state is None:
            raise NotFoundError("Turn not found")
        next_state = finish_turn_state(
            state, outcome, is_current=self._current_turns[thread_id] == turn_id
        )
        if next_state is state:
            return state
        if next_state is not TurnState.WAITING:
            self._cancel_pending_callbacks(thread_id, turn_id=turn_id)
        turns[turn_id] = next_state
        return next_state

    async def pause_for_approval(
        self,
        thread_id: str,
        turn_id: str,
        checkpoint: ApprovalCheckpoint,
        context: Context,
    ) -> None:
        self._require_running_turn(thread_id, turn_id)
        if self._current_forms.get(thread_id) or any(
            callback.status == "pending"
            for callback in self._callbacks.get(thread_id, {}).values()
        ):
            raise ConflictError("The turn already has another pending input")
        self._approvals[thread_id] = checkpoint.model_copy(deep=True)
        self._turns[thread_id][turn_id] = TurnState.WAITING

    def _require_pending_approval(
        self, thread_id: str, turn_id: str
    ) -> ApprovalCheckpoint:
        self._require_thread(thread_id)
        checkpoint = self._approvals.get(thread_id)
        if (
            checkpoint is None
            or self._require_current_turn(thread_id, turn_id) is not TurnState.WAITING
        ):
            raise ConflictError("The approval is no longer pending")
        return checkpoint

    async def load_pending_approval(
        self, thread_id: str, turn_id: str, context: Context
    ) -> tuple[str, ...]:
        return self._require_pending_approval(thread_id, turn_id).pending_call_ids

    async def claim_approval(
        self,
        thread_id: str,
        turn_id: str,
        decisions: Mapping[str, bool],
        context: Context,
        *,
        next_turn_id: str,
    ) -> ApprovalCheckpoint:
        checkpoint = self._require_pending_approval(thread_id, turn_id)
        validate_approval_decisions(checkpoint, decisions)
        self._require_new_turn(thread_id, next_turn_id)
        self._replace_current_turn(thread_id, next_turn_id, continuing=True)
        return checkpoint

    async def patch_thread(
        self,
        thread_id: str,
        patch: ThreadPatch,
        context: Context,
        *,
        turn_id: str | None = None,
    ) -> ThreadMetadata:
        self._require_running_turn(thread_id, turn_id)
        current = self.threads.get(thread_id)
        if current is None:
            raise NotFoundError(f"Thread {thread_id} not found")
        updated = apply_thread_patch(current, patch)
        self.threads[thread_id] = updated.model_copy(deep=True)
        return updated.model_copy(deep=True)

    async def load_threads(
        self, limit: int, after: str | None, order: str, context: Context
    ) -> Page[ThreadMetadata]:
        return self._page(self.threads.values(), after, limit, order)

    async def load_thread_items(
        self,
        thread_id: str,
        after: str | None,
        limit: int,
        order: str,
        context: Context,
        *,
        include_hidden: bool = True,
    ) -> Page[ThreadItem]:
        items = self.items.get(thread_id, {}).values()
        callbacks = self._callbacks.get(thread_id, {})
        rows = (
            items
            if include_hidden
            else (
                item
                for item in items
                if item.type not in HIDDEN_ITEM_TYPES
                and (
                    not isinstance(item, ClientToolCallItem)
                    or item.status == "completed"
                    or (item.id in callbacks and callbacks[item.id].status == "pending")
                )
            )
        )
        return self._page(rows, after, limit, order)

    async def add_thread_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: Context,
        *,
        turn_id: str | None = None,
    ) -> None:
        self._require_item_scope(thread_id, item)
        self._require_running_turn(thread_id, turn_id)
        if isinstance(item, ClientToolCallItem):
            raise ConflictError("Client tool items require registration and completion")
        self._insert_item(thread_id, item)
        if turn_id is not None and isinstance(item, StructuredInputItem):
            self._current_forms.setdefault(thread_id, set()).add(item.id)

    def _insert_item(self, thread_id: str, item: ThreadItem) -> None:
        items = self.items.setdefault(thread_id, {})
        if item.id in self._callbacks.get(thread_id, {}):
            raise ConflictError("The client tool callback ID is already reserved")
        if item.id in items:
            raise ValueError(f"Item {item.id} already exists in thread {thread_id}")
        stored = item.model_copy(deep=True)
        if isinstance(stored, UserMessageItem):
            self._cancel_pending_callbacks(thread_id)
        items[item.id] = stored

    async def save_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: Context,
        *,
        turn_id: str | None = None,
    ) -> None:
        self._require_item_scope(thread_id, item)
        self._require_running_turn(thread_id, turn_id)
        items = self.items.setdefault(thread_id, {})
        current = items.get(item.id)
        if (
            isinstance(item, ClientToolCallItem)
            or isinstance(current, ClientToolCallItem)
            or item.id in self._callbacks.get(thread_id, {})
        ):
            raise ConflictError("Client tool items require registration and completion")
        stored = item.model_copy(deep=True)
        if current is None and isinstance(stored, UserMessageItem):
            self._cancel_pending_callbacks(thread_id)
        items[item.id] = stored
        if isinstance(stored, StructuredInputItem):
            if turn_id is not None:
                self._current_forms.setdefault(thread_id, set()).add(item.id)
        elif thread_id in self._current_forms:
            self._current_forms[thread_id].discard(item.id)

    def _require_item_scope(self, thread_id: str, item: ThreadItem) -> None:
        if item.thread_id != thread_id:
            raise ValueError("Item must belong to the requested thread")
        self._require_thread(thread_id)

    def _require_thread(self, thread_id: str) -> None:
        if thread_id not in self.threads:
            raise NotFoundError(f"Thread {thread_id} not found")

    async def register_client_tool_call(
        self,
        thread_id: str,
        item: ClientToolCallItem,
        invocation: ClientToolInvocation,
        context: Context,
    ) -> None:
        validate_client_tool_registration(thread_id, item, invocation)
        self._require_running_turn(thread_id, invocation.turn_id)
        callbacks = self._callbacks.setdefault(thread_id, {})
        if any(callback.status == "pending" for callback in callbacks.values()):
            raise ConflictError("The thread already has a pending client tool callback")
        stored = invocation.model_copy(deep=True)
        self._insert_item(thread_id, item)
        callbacks[item.id] = _ClientToolCallback(stored)

    def _load_callback(self, thread_id: str, item_id: str) -> _ClientToolCallback:
        callback = self._callbacks.get(thread_id, {}).get(item_id)
        if callback is None:
            raise NotFoundError("Client tool callback not found")
        return callback

    async def load_client_tool_invocation(
        self, thread_id: str, item_id: str, context: Context
    ) -> ClientToolInvocation:
        return self._load_callback(thread_id, item_id).invocation.model_copy(deep=True)

    async def load_client_tool_status(
        self, thread_id: str, item_id: str, context: Context
    ) -> ClientToolCallbackStatus:
        return self._load_callback(thread_id, item_id).status

    async def cancel_client_tool_call(
        self,
        thread_id: str,
        item_id: str,
        context: Context,
        *,
        turn_id: str | None = None,
    ) -> None:
        self._require_running_turn(thread_id, turn_id)
        self._cancel_pending_callbacks(thread_id, item_id, turn_id=turn_id)

    def _cancel_pending_callbacks(
        self,
        thread_id: str,
        item_id: str | None = None,
        *,
        turn_id: str | None = None,
    ) -> None:
        callbacks = self._callbacks.get(thread_id, {})
        for callback_id, callback in callbacks.items():
            if (
                callback.status == "pending"
                and (item_id is None or callback_id == item_id)
                and (turn_id is None or callback.invocation.turn_id == turn_id)
            ):
                callback.status = "cancelled"

    async def claim_pending_item(
        self,
        thread_id: str,
        expected: PendingTurnItem,
        replacement: PendingTurnItem,
        context: Context,
        *,
        next_turn_id: str | None = None,
    ) -> ClientToolInvocation | None:
        self._require_thread(thread_id)
        if next_turn_id is not None:
            self._require_new_turn(thread_id, next_turn_id)
        items = self.items.get(thread_id, {})
        current = items.get(expected.id)
        if current is None:
            raise NotFoundError(f"Item {expected.id} not found in thread {thread_id}")
        validate_pending_claim(current, expected, replacement)
        stored = replacement.model_copy(deep=True)
        claimed = None
        if isinstance(expected, StructuredInputItem):
            owner = self._current_turns.get(thread_id)
            if (
                owner is not None
                and self._turns[thread_id][owner]
                in (TurnState.ACCEPTED, TurnState.RUNNING)
                and expected.id not in self._current_forms.get(thread_id, ())
            ):
                raise ConflictError("A newer reply is active on this thread")
            if thread_id in self._current_forms:
                self._current_forms[thread_id].discard(expected.id)
        else:
            if next_turn_id is None:
                raise ValueError("A client tool claim requires a continuation turn ID")
            callback = self._callbacks.get(thread_id, {}).get(expected.id)
            if callback is None or callback.status != "pending":
                raise ConflictError("The client tool callback is no longer pending")
            if self._require_current_turn(
                thread_id, callback.invocation.turn_id
            ) not in (
                TurnState.RUNNING,
                TurnState.WAITING,
            ):
                raise ConflictError(
                    "The client tool callback no longer owns this thread"
                )
            invocation = callback.invocation.model_copy(
                update={"continuation_turn_id": next_turn_id}
            )
            claimed = invocation.model_copy(deep=True)
            callback.invocation = invocation
            callback.status = "completed"
        items[expected.id] = stored
        if next_turn_id is not None:
            self._replace_current_turn(
                thread_id,
                next_turn_id,
                continuing=isinstance(expected, ClientToolCallItem),
            )
        return claimed

    async def truncate_after(
        self,
        thread_id: str,
        item_id: str,
        context: Context,
        *,
        next_turn_id: str | None = None,
    ) -> UserMessageItem:
        self._require_thread(thread_id)
        if next_turn_id is not None:
            self._require_new_turn(thread_id, next_turn_id)
        items = self.items.get(thread_id, {})
        item = items.get(item_id)
        if item is None:
            raise NotFoundError(f"Item {item_id} not found in thread {thread_id}")
        if not isinstance(item, UserMessageItem):
            raise ConflictError("A retry must start from a user message")
        target = self._sort_key(item)
        later = [row.id for row in items.values() if self._sort_key(row) > target]
        retained = item.model_copy(deep=True)
        if next_turn_id is not None:
            self._replace_current_turn(thread_id, next_turn_id)
        else:
            self._cancel_pending_callbacks(thread_id)
        for later_id in later:
            del items[later_id]
        if thread_id in self._current_forms:
            self._current_forms[thread_id].difference_update(later)
        return retained

    async def load_item(
        self, thread_id: str, item_id: str, context: Context
    ) -> ThreadItem:
        item = self.items.get(thread_id, {}).get(item_id)
        if item is None:
            raise NotFoundError(f"Item {item_id} not found in thread {thread_id}")
        return item.model_copy(deep=True)

    async def delete_thread(self, thread_id: str, context: Context) -> None:
        self.threads.pop(thread_id, None)
        self.items.pop(thread_id, None)
        self._callbacks.pop(thread_id, None)
        self._approvals.pop(thread_id, None)
        self._turns.pop(thread_id, None)
        self._current_turns.pop(thread_id, None)
        self._current_forms.pop(thread_id, None)

    async def delete_thread_item(
        self,
        thread_id: str,
        item_id: str,
        context: Context,
        *,
        turn_id: str | None = None,
    ) -> None:
        self._require_running_turn(thread_id, turn_id)
        self._cancel_pending_callbacks(thread_id, item_id)
        self.items.get(thread_id, {}).pop(item_id, None)
        if thread_id in self._current_forms:
            self._current_forms[thread_id].discard(item_id)

    @staticmethod
    def _sort_key(row: ThreadMetadata | ThreadItem) -> tuple[datetime, str]:
        return row.created_at.astimezone(UTC), row.id

    def _page[T: ThreadMetadata | ThreadItem](
        self, rows: Iterable[T], after: str | None, limit: int, order: str
    ) -> Page[T]:
        ordered = sorted(rows, key=self._sort_key, reverse=order == "desc")
        start = 0
        if after is not None:
            for index, row in enumerate(ordered):
                if row.id == after:
                    start = index + 1
                    break
            else:
                raise NotFoundError(f"Cursor {after} not found")

        data = ordered[start : start + limit]
        has_more = bool(data) and start + len(data) < len(ordered)
        return Page(
            data=[row.model_copy(deep=True) for row in data],
            has_more=has_more,
            after=data[-1].id if has_more else None,
        )
