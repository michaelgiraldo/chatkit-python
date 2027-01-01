"""Durable, caller-scoped SQLite storage for single-host ChatKit apps."""

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing, suppress
from datetime import UTC, datetime
from functools import partial, wraps
from hashlib import sha256
from pathlib import Path
from threading import Lock
from types import CoroutineType, MappingProxyType
from typing import Any, Concatenate, Protocol, cast
from uuid import uuid4

from agents.run_input_queue import RemoteRunInputQueue
from anyio import CancelScope
from pydantic import BaseModel, JsonValue, TypeAdapter

from turnspan import _sqlite_execution, _sqlite_live_input, _sqlite_retry
from turnspan._tasks import settle_task, wait_for_task
from turnspan.attachments import (
    AttachmentRecord,
    AttachmentRecordStore,
    DeletingAttachment,
    PendingAttachment,
    ReadyAttachment,
    bind_attachment,
)
from turnspan.diagnostics import Stage
from turnspan.errors import (
    ConfigurationError,
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    TurnSupersededError,
)
from turnspan.execution import (
    EffectOutcome,
    EffectReceipt,
    ExecutionAttempt,
    ExecutionStatus,
    OperationBinding,
    OperationReceipt,
    WaitReason,
)
from turnspan.logger import log_failure
from turnspan.memory import ModelHistory
from turnspan.models import (
    AssistantMessageItem,
    ClientToolCallItem,
    Page,
    StructuredInputItem,
    ThreadItem,
    ThreadMetadata,
    UserMessageItem,
    WidgetItem,
)
from turnspan.operations import StructuredInputSubmission
from turnspan.store import (
    HIDDEN_ITEM_TYPES,
    ApprovalReceipt,
    ApprovalThreadStore,
    ClientToolCallbackStatus,
    ClientToolThreadStore,
    LiveInputStore,
    PendingTurnItem,
    RetryTarget,
    ThreadPatch,
    apply_thread_patch,
    require_active_thread,
    validate_approval_decisions,
    validate_client_tool_registration,
    validate_pending_claim,
)
from turnspan.turns import (
    ApprovalCheckpoint,
    ApprovalTurn,
    ClientToolInvocation,
    TurnOutcome,
    TurnState,
    finish_turn_state,
)
from turnspan.widget_models import WidgetRoot


class UserContext(Protocol):
    """Request context supplied by the application."""

    @property
    def user_id(self) -> str: ...


class _ThreadData(BaseModel):
    thread: ThreadMetadata


class _ItemData(BaseModel):
    item: ThreadItem
    widget_revision: str | None = None
    form_turn_id: str | None = None
    form_successor_id: str | None = None
    form_submission: StructuredInputSubmission | None = None


def _sort_timestamp(created_at: datetime) -> str:
    # Sort timestamps on the same UTC timeline, including legacy local timestamps.
    return created_at.astimezone(UTC).isoformat(timespec="microseconds")


def _run_locked[T](lock: Lock, operation: Callable[[], T]) -> T:
    with lock:
        return operation()


async def _run_sqlite[T](
    lock: Lock,
    operation: Callable[[], T],
    *,
    abandon: Callable[[], None] | None = None,
) -> T:
    # Own the task so cancellation leaves its result or exception observable.
    # Waiting for a worker to finish alone cannot tell a new admission from a replay.
    worker = asyncio.create_task(
        asyncio.to_thread(_run_locked, lock, operation), name="chatkit-sqlite-operation"
    )
    try:
        return await wait_for_task(worker)
    except asyncio.CancelledError:
        with CancelScope(shield=True):
            try:
                # A duplicate admission only read an existing receipt. Its
                # cancellation must never abandon the original caller's turn.
                result = await settle_task(worker)
                if abandon is not None and not isinstance(result, OperationReceipt):
                    await settle_task(
                        asyncio.create_task(
                            asyncio.to_thread(_run_locked, lock, abandon),
                            name="chatkit-sqlite-abandon-turn",
                        )
                    )
            except TurnSupersededError:
                # Parallel SDK tools can lose the same turn. Cancelling the
                # remaining reads after the first denial is normal.
                pass
            except Exception as error:
                log_failure(
                    Stage.SETTLE_CANCELLED_SQLITE_WORK, error, level=logging.WARNING
                )
        raise


def _on_worker[TStore: SQLiteThreadStore[Any], **P, T](
    operation: Callable[Concatenate[TStore, P], T],
) -> Callable[Concatenate[TStore, P], CoroutineType[Any, Any, T]]:
    @wraps(operation)
    async def run(store: TStore, /, *args: P.args, **kwargs: P.kwargs) -> T:
        return await _run_sqlite(
            store._operations, partial(operation, store, *args, **kwargs)
        )

    return run


_ATTACHMENT_RECORD = TypeAdapter[AttachmentRecord](AttachmentRecord)
_APPROVAL_DECISIONS = TypeAdapter(dict[str, bool])
_MODEL_ITEMS = TypeAdapter(list[dict[str, JsonValue]])
_SCHEMA_VERSION = 5
# Bound the extra pagination lookahead row to a SQLite signed integer.
_SQLITE_MAX_INTEGER = 2**63 - 1


class SQLiteThreadStore[TContext: UserContext](
    ClientToolThreadStore[TContext],
    ApprovalThreadStore[TContext],
    LiveInputStore[TContext],
    AttachmentRecordStore[TContext],
):
    """A durable local store with a database transaction per write."""

    def __init__(self, db_path: str | Path):
        if str(db_path) in ("", ":memory:"):
            raise ConfigurationError(
                "SQLiteThreadStore requires a database file. An empty path or "
                "':memory:' creates a separate database for each connection."
            )
        self.db_path = db_path
        # Shared-cache connections can raise SQLITE_LOCKED instead of waiting.
        self._operations = Lock()
        self._migrate_schema()

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            uri=True,
            # The sqlite3 stub does not include the documented legacy sentinel.
            autocommit=sqlite3.LEGACY_TRANSACTION_CONTROL,  # pyright: ignore[reportArgumentType]
        )
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _migrate_schema(self) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == _SCHEMA_VERSION:
                return
            if version not in (0, 1, 2, 3, 4):
                raise ConfigurationError(
                    f"Unsupported Turnspan SQLite schema version {version}."
                )
            if version == 0:
                # Version zero includes empty files and the pre-package example schema.
                self._create_schema(conn)
            if version in (0, 1):
                self._create_memory_schema(conn)
            if version < 3:
                self._migrate_transcript(conn)
            if version < 4:
                _sqlite_execution.create_schema(conn)
                _sqlite_retry.create_schema(conn)
                _sqlite_execution.create_requests_schema(conn)
            _sqlite_live_input.create_schema(conn)
            conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @staticmethod
    def _create_schema(conn: sqlite3.Connection) -> None:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS attachment_records (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            data TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS threads (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            data TEXT NOT NULL,
            UNIQUE (id, user_id)
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS thread_turns (
            id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            state TEXT NOT NULL,
            is_current INTEGER NOT NULL CHECK (is_current IN (0, 1)),
            PRIMARY KEY (thread_id, user_id, id),
            FOREIGN KEY (thread_id, user_id) REFERENCES threads (id, user_id)
                ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS one_current_turn
            ON thread_turns (thread_id, user_id) WHERE is_current = 1"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS client_tool_callbacks (
            id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'completed', 'cancelled')),
            turn_id TEXT NOT NULL,
            invocation TEXT NOT NULL,
            PRIMARY KEY (thread_id, user_id, id),
            FOREIGN KEY (thread_id, user_id) REFERENCES threads (id, user_id)
                ON DELETE CASCADE,
            FOREIGN KEY (thread_id, user_id, turn_id) REFERENCES thread_turns (thread_id, user_id, id)
                ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS one_pending_client_tool_callback
            ON client_tool_callbacks (thread_id, user_id) WHERE status = 'pending'"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS approval_checkpoints (
            thread_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            checkpoint TEXT NOT NULL,
            PRIMARY KEY (thread_id, user_id, turn_id),
            FOREIGN KEY (thread_id, user_id, turn_id)
                REFERENCES thread_turns (thread_id, user_id, id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS threads_by_user ON threads (user_id, created_at, id)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS approval_receipts (
            thread_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            parent_turn_id TEXT NOT NULL,
            successor_turn_id TEXT NOT NULL,
            decisions TEXT NOT NULL,
            checkpoint TEXT,
            PRIMARY KEY (thread_id, user_id, parent_turn_id),
            UNIQUE (thread_id, user_id, successor_turn_id),
            FOREIGN KEY (thread_id, user_id, parent_turn_id)
                REFERENCES thread_turns (thread_id, user_id, id) ON DELETE CASCADE,
            FOREIGN KEY (thread_id, user_id, successor_turn_id)
                REFERENCES thread_turns (thread_id, user_id, id) ON DELETE CASCADE
            )"""
        )

    @staticmethod
    def _create_memory_schema(conn: sqlite3.Connection) -> None:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS model_exchanges (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id TEXT NOT NULL, user_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                items TEXT NOT NULL, response_id TEXT, resets_history INTEGER NOT NULL DEFAULT 0,
                committed INTEGER NOT NULL DEFAULT 0,
                UNIQUE(thread_id, user_id, turn_id),
                FOREIGN KEY(thread_id, user_id, turn_id)
                    REFERENCES thread_turns(thread_id, user_id, id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE INDEX IF NOT EXISTS exchanges_by_thread ON model_exchanges
                (thread_id, user_id, committed, sequence)"""
        )

    @staticmethod
    def _migrate_transcript(conn: sqlite3.Connection) -> None:
        # The previous items table was append-only apart from in-place edits
        # and deletions. Its rowid captures admission order even when message
        # preparation finished out of order. Make this position durable.
        has_items = conn.execute("PRAGMA table_info(items)").fetchone() is not None
        has_parents = (
            conn.execute("PRAGMA table_info(model_message_parents)").fetchone()
            is not None
        )
        if has_parents:
            conn.execute("ALTER TABLE model_message_parents RENAME TO old_parents")
        if has_items:
            conn.execute("ALTER TABLE items RENAME TO old_items")
        conn.execute(
            """CREATE TABLE items (
                position INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                thread_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                data TEXT NOT NULL,
                FOREIGN KEY (thread_id, user_id) REFERENCES threads (id, user_id)
                    ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE TABLE model_message_parents (
                message_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
                parent_sequence INTEGER NOT NULL
            )"""
        )
        if has_items:
            conn.execute(
                """INSERT INTO items (position, id, thread_id, user_id, data)
                   SELECT rowid, id, thread_id, user_id, data FROM old_items"""
            )
        if has_parents:
            conn.execute(
                """INSERT INTO model_message_parents (message_id, parent_sequence)
                   SELECT message_id, parent_sequence FROM old_parents"""
            )
            conn.execute("DROP TABLE old_parents")
        if has_items:
            conn.execute("DROP TABLE old_items")
        conn.execute(
            "CREATE INDEX items_by_thread ON items (thread_id, user_id, position)"
        )

    @staticmethod
    def _record_model_parent(
        conn: sqlite3.Connection, thread_id: str, user_id: str, message_id: str
    ) -> None:
        conn.execute(
            """INSERT INTO model_message_parents (message_id, parent_sequence)
                SELECT ?, COALESCE(MAX(sequence), 0) FROM model_exchanges
                WHERE thread_id = ? AND user_id = ? AND committed = 1""",
            (message_id, thread_id, user_id),
        )

    @_on_worker
    def load_model_history(
        self,
        thread_id: str,
        turn_id: str,
        context: TContext,
        *,
        max_exchanges: int | None,
    ) -> ModelHistory:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN")
            scope = (thread_id, context.user_id)
            self._require_running_turn(conn, *scope, turn_id)
            # Filter before finding a reset or applying the replay limit. The
            # old suffix is still published while this candidate is running.
            branch = """WITH branch AS NOT MATERIALIZED (
                SELECT * FROM model_exchanges WHERE thread_id = ? AND user_id = ?
                    AND committed = 1 AND NOT EXISTS (
                        SELECT 1 FROM retry_candidates AS r
                        WHERE r.thread_id = model_exchanges.thread_id
                          AND r.user_id = model_exchanges.user_id
                          AND model_exchanges.sequence > r.parent
                          AND model_exchanges.sequence <= r.exchange_head
                    )
            )"""
            if max_exchanges == 0:
                row = conn.execute(
                    branch
                    + " SELECT response_id FROM branch ORDER BY sequence DESC LIMIT 1",
                    scope,
                ).fetchone()
                return ModelHistory(response_id=row[0] if row else None)
            rows = conn.execute(
                branch
                + """
                    SELECT items, response_id FROM branch WHERE sequence >= COALESCE((
                        SELECT MAX(sequence) FROM branch WHERE resets_history = 1
                    ), 0) ORDER BY sequence DESC LIMIT ?""",
                (*scope, -1 if max_exchanges is None else max_exchanges),
            ).fetchall()
            return ModelHistory(
                items=[
                    item
                    for row in reversed(rows)
                    for item in _MODEL_ITEMS.validate_json(row[0])
                ],
                response_id=rows[0][1] if rows else None,
            )

    @_on_worker
    def stage_model_exchange(
        self, thread_id: str, turn_id: str, exchange: ModelHistory, context: TContext
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            self._require_running_turn(conn, *scope)
            self._insert_model_exchange(conn, scope, exchange, committed=False)

    @staticmethod
    def _insert_model_exchange(
        conn: sqlite3.Connection,
        scope: tuple[str, str, str],
        exchange: ModelHistory,
        *,
        committed: bool,
    ) -> None:
        conn.execute(
            """INSERT INTO model_exchanges
            (thread_id, user_id, turn_id, items, response_id, resets_history, committed)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                *scope,
                _MODEL_ITEMS.dump_json(exchange.items).decode(),
                exchange.response_id,
                exchange.resets_history,
                committed,
            ),
        )

    @_on_worker
    def commit_model_reply(
        self,
        thread_id: str,
        turn_id: str,
        item: AssistantMessageItem,
        exchange: ModelHistory,
        context: TContext,
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            self._require_running_turn(conn, *scope)
            self._insert_item(conn, thread_id, context.user_id, item, turn_id=turn_id)
            self._insert_model_exchange(conn, scope, exchange, committed=True)
            self._finish_turn_in_transaction(conn, scope, TurnOutcome.COMPLETED)

    @staticmethod
    def _load_thread(
        conn: sqlite3.Connection, thread_id: str, user_id: str
    ) -> ThreadMetadata:
        row = conn.execute(
            "SELECT data FROM threads WHERE id = ? AND user_id = ?",
            (thread_id, user_id),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Thread {thread_id} not found")
        return _ThreadData.model_validate_json(row[0]).thread

    @_on_worker
    def load_thread(self, thread_id: str, context: TContext) -> ThreadMetadata:
        with closing(self._create_connection()) as conn:
            return self._load_thread(conn, thread_id, context.user_id)

    @_on_worker
    def create_attachment_record(
        self, record: PendingAttachment | ReadyAttachment, context: TContext
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            inserted = conn.execute(
                """INSERT INTO attachment_records (id, user_id, data)
                VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                (record.attachment.id, context.user_id, record.model_dump_json()),
            )
            if not inserted.rowcount:
                raise ConflictError("The attachment ID is already reserved.")

    def _load_attachment_record(
        self, conn: sqlite3.Connection, attachment_id: str, user_id: str
    ) -> AttachmentRecord:
        row = conn.execute(
            "SELECT data FROM attachment_records WHERE id = ? AND user_id = ?",
            (attachment_id, user_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("Attachment is unavailable.")
        return _ATTACHMENT_RECORD.validate_json(row[0])

    @_on_worker
    def load_attachment_record(
        self, attachment_id: str, context: TContext
    ) -> AttachmentRecord:
        with closing(self._create_connection()) as conn:
            return self._load_attachment_record(conn, attachment_id, context.user_id)

    @_on_worker
    def begin_attachment_deletion(
        self, attachment_id: str, context: TContext
    ) -> DeletingAttachment:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (attachment_id, context.user_id)
            record = self._load_attachment_record(conn, *scope)
            if isinstance(record, DeletingAttachment):
                return record
            claim = DeletingAttachment(
                attachment=record.attachment, claim_id=uuid4().hex
            )
            conn.execute(
                "UPDATE attachment_records SET data = ? WHERE id = ? AND user_id = ?",
                (claim.model_dump_json(), *scope),
            )
            return claim

    @_on_worker
    def finish_attachment_deletion(
        self, attachment_id: str, claim_id: str, context: TContext
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute(
                """DELETE FROM attachment_records WHERE id = ? AND user_id = ?
                AND json_extract(data, '$.state') = 'deleting'
                AND json_extract(data, '$.claim_id') = ?""",
                (attachment_id, context.user_id, claim_id),
            )

    @_on_worker
    def load_operation(
        self, binding: OperationBinding, context: TContext
    ) -> OperationReceipt | None:
        with closing(self._create_connection()) as conn:
            return _sqlite_execution.lookup_request(conn, context.user_id, binding)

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
        return await _run_sqlite(
            self._operations,
            partial(
                self._begin_turn,
                thread_id,
                turn_id,
                context,
                message=message,
                create_thread=create_thread,
                verified_attachments=verified_attachments,
                binding=binding,
            ),
            abandon=partial(self._abandon_accepted_turn, thread_id, turn_id, context),
        )

    def _begin_turn(
        self,
        thread_id: str,
        turn_id: str,
        context: TContext,
        *,
        message: UserMessageItem | None,
        create_thread: ThreadMetadata | None,
        verified_attachments: tuple[ReadyAttachment, ...],
        binding: OperationBinding | None,
    ) -> OperationReceipt | None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if binding is not None:
                prior = _sqlite_execution.lookup_request(conn, context.user_id, binding)
                if prior is not None:
                    return prior
            scope = (thread_id, context.user_id)
            if create_thread is not None:
                if create_thread.id != thread_id:
                    raise ValueError("New thread must use the requested thread ID")
                inserted = conn.execute(
                    """INSERT INTO threads (id, user_id, created_at, data)
                    VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                    (
                        *scope,
                        _sort_timestamp(create_thread.created_at),
                        _ThreadData(thread=create_thread).model_dump_json(),
                    ),
                )
                if not inserted.rowcount:
                    raise ConflictError("The thread already exists")
            self._set_current_turn(conn, *scope, turn_id)
            attachments = message.attachments if message is not None else ()
            for attachment, verified in zip(
                attachments, verified_attachments, strict=True
            ):
                record = self._load_attachment_record(
                    conn, attachment.id, context.user_id
                )
                bound = bind_attachment(record, verified, attachment, thread_id)
                conn.execute(
                    "UPDATE attachment_records SET data = ? WHERE id = ? AND user_id = ?",
                    (bound.model_dump_json(), attachment.id, context.user_id),
                )
            if message is not None:
                self._insert_item(conn, *scope, message)
            if binding is not None:
                conn.execute(
                    """INSERT INTO execution_requests
                       (thread_id, user_id, turn_id, key_digest, payload_digest)
                       VALUES(?,?,?,?,?)""",
                    (*scope, turn_id, binding.key_digest, binding.payload_digest),
                )
        return None

    def _set_current_turn(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        user_id: str,
        turn_id: str | None,
        *,
        continuing: bool = False,
    ) -> None:
        scope = (thread_id, user_id)
        parent = None
        if continuing:
            (parent,) = conn.execute(
                """SELECT id FROM thread_turns WHERE thread_id=? AND user_id=? AND is_current=1""",
                scope,
            ).fetchone()
        # Check the latest status under the same write lock as supersession.
        require_active_thread(self._load_thread(conn, *scope))
        if not continuing:
            _sqlite_retry.settle(conn, scope, publish=False)
        conn.execute(
            "DELETE FROM model_exchanges WHERE thread_id = ? AND user_id = ? AND committed = 0",
            scope,
        )
        conn.execute(
            """UPDATE approval_receipts SET checkpoint = NULL
            WHERE thread_id = ? AND user_id = ? AND checkpoint IS NOT NULL""",
            scope,
        )
        conn.execute(
            """UPDATE thread_turns SET is_current = 0, state = CASE
                WHEN state IN (?, ?, ?) THEN ? ELSE state END
            WHERE thread_id = ? AND user_id = ? AND is_current = 1""",
            (
                TurnState.ACCEPTED,
                TurnState.RUNNING,
                TurnState.WAITING,
                TurnState.WAITING if continuing else TurnState.SUPERSEDED,
                *scope,
            ),
        )
        if turn_id is not None:
            inserted = conn.execute(
                """INSERT INTO thread_turns (thread_id, user_id, id, state, is_current)
                VALUES (?, ?, ?, ?, 1) ON CONFLICT(thread_id, user_id, id) DO NOTHING""",
                (*scope, turn_id, TurnState.ACCEPTED),
            )
            if not inserted.rowcount:
                raise ConflictError("The turn ID is already reserved")
            _sqlite_execution.admit(conn, (*scope, turn_id), parent)
        self._cancel_pending_callbacks(conn, *scope)
        conn.execute(
            "DELETE FROM approval_checkpoints WHERE thread_id = ? AND user_id = ?",
            scope,
        )

    @staticmethod
    def _load_turn(
        conn: sqlite3.Connection, thread_id: str, user_id: str, turn_id: str
    ) -> tuple[TurnState, bool] | None:
        row = conn.execute(
            """SELECT state, is_current FROM thread_turns
            WHERE thread_id = ? AND user_id = ? AND id = ?""",
            (thread_id, user_id, turn_id),
        ).fetchone()
        return (TurnState(row[0]), bool(row[1])) if row is not None else None

    def _require_current_turn(
        self, conn: sqlite3.Connection, thread_id: str, user_id: str, turn_id: str
    ) -> TurnState:
        turn = self._load_turn(conn, thread_id, user_id, turn_id)
        if turn is None or not turn[1]:
            raise TurnSupersededError("The turn no longer owns this thread")
        return turn[0]

    def _require_running_turn(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        user_id: str,
        turn_id: str | None,
    ) -> None:
        if (
            turn_id is not None
            and self._require_current_turn(conn, thread_id, user_id, turn_id)
            != TurnState.RUNNING
        ):
            raise ConflictError("Only a running turn can change the thread")

    @staticmethod
    def _write_turn_state(
        conn: sqlite3.Connection, scope: tuple[str, str, str], state: TurnState
    ) -> None:
        conn.execute(
            """UPDATE thread_turns SET state = ?
            WHERE thread_id = ? AND user_id = ? AND id = ?""",
            (state, *scope),
        )

    async def start_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionAttempt:
        return await _run_sqlite(
            self._operations,
            partial(self._start_turn, thread_id, turn_id, context),
            abandon=partial(self._cancel_started_turn, thread_id, turn_id, context),
        )

    def _start_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionAttempt:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            if self._require_current_turn(conn, *scope) != TurnState.ACCEPTED:
                raise ConflictError("Only an accepted turn can start")
            require_active_thread(self._load_thread(conn, thread_id, context.user_id))
            self._write_turn_state(conn, scope, TurnState.RUNNING)
            execution_id, revision = conn.execute(
                """UPDATE execution_attempts SET started_at=?
                WHERE thread_id=? AND user_id=? AND turn_id=?
                RETURNING execution_id, revision""",
                (datetime.now(UTC).isoformat(), *scope),
            ).fetchone()
            self._clear_approval_input(conn, scope)
            return ExecutionAttempt(execution_id, revision, turn_id)

    def _cancel_started_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> None:
        # Only a successful start whose caller was cancelled reaches this path.
        with suppress(NotFoundError):
            self._finish_turn(thread_id, turn_id, TurnOutcome.CANCELLED, context)

    @_on_worker
    def require_current_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> None:
        with closing(self._create_connection()) as conn:
            self._require_current_turn(conn, thread_id, context.user_id, turn_id)

    @_on_worker
    def require_running_turn(
        self,
        thread_id: str,
        turn_id: str,
        context: TContext,
        *,
        starting_tool: bool = False,
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            scope = (thread_id, context.user_id, turn_id)
            if starting_tool:
                conn.execute("BEGIN IMMEDIATE")
            if self._require_current_turn(conn, *scope) is not TurnState.RUNNING:
                raise TurnSupersededError("The turn cannot start more work")
            if starting_tool:
                conn.execute(
                    """UPDATE execution_attempts SET local_tool_starts=local_tool_starts+1
                    WHERE thread_id=? AND user_id=? AND turn_id=?""",
                    scope,
                )

    def live_input_queue(
        self, thread_id: str, turn_id: str, context: TContext, *, producer: bool
    ) -> RemoteRunInputQueue:
        """Return a fresh handle for one authorized owner, thread and turn."""
        return _sqlite_live_input.LiveInputQueue(
            self, (thread_id, context.user_id, turn_id), producer=producer
        )

    @_on_worker
    def _live_input_transaction[T](
        self,
        scope: tuple[str, str, str],
        operation: Callable[[sqlite3.Connection], T],
        *,
        producer: bool,
        write: bool,
    ) -> T:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if producer:
                # The SDK can acknowledge a duplicate from a read alone.
                # Recheck ownership under the write lock before every patch.
                require_active_thread(self._load_thread(conn, *scope[:2]))
                self._require_running_turn(conn, *scope)
            elif self._load_turn(conn, *scope) is None:
                # An old consumer can settle its queue after supersession,
                # but deletion must permanently remove the associated data.
                raise NotFoundError("Turn not found")
            return operation(conn)

    @_on_worker
    def reserve_effect(
        self, thread_id: str, turn_id: str, key: str, context: TContext
    ) -> EffectReceipt:
        if not isinstance(key, str) or not key.strip() or len(key) > 256:
            raise ValueError("Provide a nonblank effect key of up to 256 characters.")
        digest = sha256(key.encode()).hexdigest()
        effect_id = uuid4().hex
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            self._require_running_turn(conn, *scope)
            inserted = conn.execute(
                """INSERT INTO execution_effects
                (thread_id,user_id,turn_id,key_digest,effect_id,outcome)
                VALUES(?,?,?,?,?,'unknown')
                ON CONFLICT(thread_id,user_id,key_digest) DO NOTHING""",
                (*scope, digest, effect_id),
            )
            if not inserted.rowcount:
                raise ConflictError(
                    "This operation is already reserved. Verify its outcome."
                )
            return EffectReceipt(effect_id, turn_id, EffectOutcome.UNKNOWN)

    @_on_worker
    def resolve_effect(
        self,
        thread_id: str,
        turn_id: str,
        effect_id: str,
        context: TContext,
        *,
        applied: bool,
    ) -> EffectReceipt:
        if type(applied) is not bool:
            raise ValueError("A confirmed outcome requires a boolean.")
        outcome = EffectOutcome.APPLIED if applied else EffectOutcome.NOT_APPLIED
        with closing(self._create_connection()) as conn, conn:
            updated = conn.execute(
                """UPDATE execution_effects SET outcome=?
                WHERE thread_id=? AND user_id=? AND turn_id=? AND effect_id=?
                AND outcome IN ('unknown', ?)""",
                (outcome, thread_id, context.user_id, turn_id, effect_id, outcome),
            )
            if not updated.rowcount:
                raise ConflictError(
                    "The reservation is unavailable or already has another outcome."
                )
            return EffectReceipt(effect_id, turn_id, outcome)

    @_on_worker
    def execution_status(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionStatus:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN")
            return _sqlite_execution.status(conn, (thread_id, context.user_id, turn_id))

    @_on_worker
    def interrupt_execution(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionStatus:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            self._require_running_turn(conn, *scope)
            self._finish_turn_in_transaction(conn, scope, TurnOutcome.FAILED)
            # Unlike normal settlement, retirement also revokes delivery.
            conn.execute(
                """UPDATE thread_turns SET is_current=0
                WHERE thread_id=? AND user_id=? AND id=?""",
                scope,
            )
            return _sqlite_execution.status(conn, scope)

    @_on_worker
    def load_turn_state(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> TurnState:
        with closing(self._create_connection()) as conn:
            turn = self._load_turn(conn, thread_id, context.user_id, turn_id)
            if turn is None:
                raise NotFoundError("Turn not found")
            return turn[0]

    async def finish_turn(
        self, thread_id: str, turn_id: str, outcome: TurnOutcome, context: TContext
    ) -> TurnState:
        return await _run_sqlite(
            self._operations,
            partial(self._finish_turn, thread_id, turn_id, outcome, context),
        )

    def _abandon_accepted_turn(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> None:
        # A cancelled request never received a stream that could own this turn.
        with suppress(NotFoundError):
            self._finish_turn(
                thread_id, turn_id, TurnOutcome.CANCELLED, context, only_accepted=True
            )

    def _finish_turn(
        self,
        thread_id: str,
        turn_id: str,
        outcome: TurnOutcome,
        context: TContext,
        *,
        only_accepted: bool = False,
    ) -> TurnState:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            return self._finish_turn_in_transaction(
                conn, scope, outcome, only_accepted=only_accepted
            )

    def _finish_turn_in_transaction(
        self,
        conn: sqlite3.Connection,
        scope: tuple[str, str, str],
        outcome: TurnOutcome,
        *,
        only_accepted: bool = False,
    ) -> TurnState:
        thread_id, user_id, turn_id = scope
        turn = self._load_turn(conn, *scope)
        if turn is None:
            raise NotFoundError("Turn not found")
        state, is_current = turn
        if only_accepted and state is not TurnState.ACCEPTED:
            return state
        if (
            is_current
            and state is TurnState.RUNNING
            and outcome in (TurnOutcome.COMPLETED, TurnOutcome.WAITING)
        ):
            if self._has_pending_input(conn, scope):
                outcome = TurnOutcome.WAITING
            elif outcome is TurnOutcome.WAITING:
                raise ConflictError("Waiting requires a pending input.")
        next_state = finish_turn_state(state, outcome, is_current=is_current)
        if next_state is state:
            return state
        if next_state is not TurnState.WAITING:
            self._cancel_pending_callbacks(conn, thread_id, user_id, turn_id=turn_id)
            self._clear_approval_input(conn, scope)
        if next_state in (TurnState.COMPLETED, TurnState.WAITING):
            conn.execute(
                """UPDATE model_exchanges SET committed = 1
                   WHERE thread_id = ? AND user_id = ? AND turn_id = ?""",
                scope,
            )
        else:
            conn.execute(
                """DELETE FROM model_exchanges WHERE thread_id = ?
                   AND user_id = ? AND turn_id = ? AND committed = 0""",
                scope,
            )
        if next_state is not TurnState.WAITING:
            _sqlite_retry.settle(
                conn, (thread_id, user_id), publish=next_state is TurnState.COMPLETED
            )
        self._write_turn_state(conn, scope, next_state)
        return next_state

    def _settle_empty_wait(
        self,
        conn: sqlite3.Connection,
        scope: tuple[str, str],
        *,
        answered: bool = False,
    ) -> None:
        """Resolve an input removed outside a running producer, under its write lock."""
        waiting = conn.execute(
            """SELECT id FROM thread_turns WHERE thread_id=? AND user_id=?
               AND is_current=1 AND state=?""",
            (*scope, TurnState.WAITING),
        ).fetchone()
        if waiting is None or self._has_pending_input(conn, (*scope, waiting[0])):
            return
        _sqlite_retry.settle(conn, scope, publish=answered)
        self._write_turn_state(
            conn,
            (*scope, waiting[0]),
            TurnState.COMPLETED if answered else TurnState.CANCELLED,
        )

    @staticmethod
    def _clear_approval_input(
        conn: sqlite3.Connection, scope: tuple[str, str, str]
    ) -> None:
        conn.execute(
            """UPDATE approval_receipts SET checkpoint = NULL
            WHERE thread_id = ? AND user_id = ? AND successor_turn_id = ?
                AND checkpoint IS NOT NULL""",
            scope,
        )

    @staticmethod
    def _has_pending_input(
        conn: sqlite3.Connection, scope: tuple[str, str, str]
    ) -> bool:
        return _sqlite_execution.wait_reason(conn, scope) is not None

    @_on_worker
    def pause_for_approval(
        self,
        thread_id: str,
        turn_id: str,
        checkpoint: ApprovalCheckpoint,
        context: TContext,
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id, turn_id)
            self._require_running_turn(conn, *scope)
            if self._has_pending_input(conn, scope):
                raise ConflictError("The turn already has another pending input")
            conn.execute(
                """INSERT INTO approval_checkpoints (thread_id, user_id, turn_id, checkpoint)
                VALUES (?, ?, ?, ?)""",
                (*scope, checkpoint.model_dump_json()),
            )
            self._write_turn_state(conn, scope, TurnState.WAITING)

    def _require_pending_approval(
        self, conn: sqlite3.Connection, thread_id: str, user_id: str, turn_id: str
    ) -> ApprovalCheckpoint:
        self._require_thread(conn, thread_id, user_id)
        row = conn.execute(
            """SELECT approval.checkpoint FROM approval_checkpoints AS approval
            JOIN thread_turns AS turn ON turn.thread_id = approval.thread_id
                AND turn.user_id = approval.user_id AND turn.id = approval.turn_id
            WHERE approval.thread_id = ? AND approval.user_id = ? AND approval.turn_id = ?
                AND turn.is_current = 1 AND turn.state = ?""",
            (thread_id, user_id, turn_id, TurnState.WAITING),
        ).fetchone()
        if row is None:
            raise ConflictError("The approval is no longer pending")
        return ApprovalCheckpoint.model_validate_json(row[0])

    @_on_worker
    def load_pending_checkpoint(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ApprovalCheckpoint:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN")
            return self._require_pending_approval(
                conn, thread_id, context.user_id, turn_id
            )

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
        return await _run_sqlite(
            self._operations,
            partial(
                self._claim_approval,
                thread_id,
                turn_id,
                dict(decisions),
                context,
                next_turn_id=next_turn_id,
                expected_checkpoint=expected_checkpoint,
            ),
        )

    def _claim_approval(
        self,
        thread_id: str,
        turn_id: str,
        decisions: Mapping[str, bool],
        context: TContext,
        *,
        next_turn_id: str,
        expected_checkpoint: ApprovalCheckpoint | None,
    ) -> ApprovalReceipt:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id)
            self._require_thread(conn, *scope)
            existing = conn.execute(
                """SELECT receipt.successor_turn_id, receipt.decisions, turn.state
                FROM approval_receipts AS receipt
                JOIN thread_turns AS turn ON turn.thread_id = receipt.thread_id
                    AND turn.user_id = receipt.user_id AND turn.id = receipt.successor_turn_id
                WHERE receipt.thread_id = ? AND receipt.user_id = ?
                    AND receipt.parent_turn_id = ?""",
                (*scope, turn_id),
            ).fetchone()
            if existing is not None:
                if any(type(decision) is not bool for decision in decisions.values()):
                    raise InvalidOperationError("Approval decisions must be booleans.")
                if _APPROVAL_DECISIONS.validate_json(existing[1]) != decisions:
                    raise ConflictError("The approval already has different decisions.")
                return ApprovalReceipt(turn_id, existing[0], TurnState(existing[2]))

            checkpoint = self._require_pending_approval(conn, *scope, turn_id)
            if checkpoint != expected_checkpoint:
                raise ConflictError(
                    "The pending approval changed before it could be claimed."
                )
            validate_approval_decisions(checkpoint, decisions)
            self._set_current_turn(conn, *scope, next_turn_id, continuing=True)
            conn.execute(
                """INSERT INTO approval_receipts (
                    thread_id, user_id, parent_turn_id, successor_turn_id, decisions, checkpoint
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    *scope,
                    turn_id,
                    next_turn_id,
                    _APPROVAL_DECISIONS.dump_json(dict(decisions)).decode("utf-8"),
                    checkpoint.model_dump_json(),
                ),
            )
            return ApprovalReceipt(turn_id, next_turn_id, TurnState.ACCEPTED)

    @_on_worker
    def load_accepted_approval(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ApprovalTurn:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN")
            scope = (thread_id, context.user_id, turn_id)
            self._require_thread(conn, thread_id, context.user_id)
            row = conn.execute(
                """SELECT parent_turn_id, decisions, checkpoint FROM approval_receipts
                WHERE thread_id = ? AND user_id = ? AND successor_turn_id = ?""",
                scope,
            ).fetchone()
            if row is None:
                raise NotFoundError("Approval successor not found")
            if (
                row[2] is None
                or self._require_current_turn(conn, *scope) != TurnState.ACCEPTED
            ):
                raise ConflictError("The approval successor is no longer accepted.")
            return ApprovalTurn(
                row[0],
                ApprovalCheckpoint.model_validate_json(row[2]),
                MappingProxyType(_APPROVAL_DECISIONS.validate_json(row[1])),
            )

    @_on_worker
    def patch_thread(
        self,
        thread_id: str,
        patch: ThreadPatch,
        context: TContext,
        *,
        turn_id: str | None = None,
        require_active: bool = False,
    ) -> ThreadMetadata:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._require_running_turn(conn, thread_id, context.user_id, turn_id)
            current = self._load_thread(conn, thread_id, context.user_id)
            if require_active:
                require_active_thread(current)
            updated = apply_thread_patch(current, patch)
            conn.execute(
                "UPDATE threads SET data = ? WHERE id = ? AND user_id = ?",
                (
                    _ThreadData(thread=updated).model_dump_json(),
                    thread_id,
                    context.user_id,
                ),
            )
        return updated

    @_on_worker
    def load_thread_items(
        self,
        thread_id: str,
        after: str | None,
        limit: int,
        order: str,
        context: TContext,
        *,
        include_hidden: bool = True,
    ) -> Page[ThreadItem]:
        if order not in ("asc", "desc"):
            raise ValueError(f"Unsupported sort order: {order}")
        if limit < 1:
            raise ValueError("Page limit must be positive")
        with closing(self._create_connection()) as conn, conn:
            condition = f"thread_id = ? AND user_id = ? AND {_sqlite_retry.PAGE_ITEM}"
            params: list[str | int | None] = [thread_id, context.user_id]
            if not include_hidden:
                condition += """
                    AND json_extract(data, '$.item.type') NOT IN (?, ?)
                    AND (
                        json_extract(data, '$.item.type') != 'client_tool_call'
                        OR json_extract(data, '$.item.status') = 'completed'
                        OR EXISTS (
                            SELECT 1 FROM client_tool_callbacks AS callback
                            WHERE callback.thread_id = items.thread_id
                                AND callback.user_id = items.user_id
                                AND callback.id = items.id
                                AND callback.status = 'pending'
                        )
                    )
                """
                params.extend(HIDDEN_ITEM_TYPES)
            query = f"SELECT data FROM items WHERE {condition}"
            if after is not None:
                conn.execute("BEGIN")
                cursor_row = conn.execute(
                    f"SELECT position FROM items WHERE {condition} AND id = ?",
                    (*params, after),
                ).fetchone()
                if cursor_row is None:
                    raise NotFoundError(f"Item {after} not found")
                comparison = ">" if order == "asc" else "<"
                query += f" AND position {comparison} ?"
                params.append(cursor_row[0])

            query += f" ORDER BY position {order} LIMIT ?"
            params.append(min(limit + 1, _SQLITE_MAX_INTEGER))

            items_cursor = conn.execute(query, params)
            items = [
                _ItemData.model_validate_json(item[0]).item for item in items_cursor
            ]
            has_more = len(items) > limit
            next_after: str | None = None
            if has_more:
                items = items[:limit]
                next_after = items[-1].id
            return Page[ThreadItem](data=items, has_more=has_more, after=next_after)

    @_on_worker
    def load_threads(
        self,
        limit: int,
        after: str | None,
        order: str,
        context: TContext,
    ) -> Page[ThreadMetadata]:
        if order not in ("asc", "desc"):
            raise ValueError(f"Unsupported sort order: {order}")
        if limit < 1:
            raise ValueError("Page limit must be positive")
        with closing(self._create_connection()) as conn, conn:
            created_after: str | None = None
            if after is not None:
                conn.execute("BEGIN")
                created_of_after_thread = conn.execute(
                    "SELECT created_at FROM threads WHERE id = ? AND user_id = ?",
                    (after, context.user_id),
                ).fetchone()
                if created_of_after_thread is None:
                    raise NotFoundError(f"Thread {after} not found")
                created_after = created_of_after_thread[0]

            query = """
                SELECT data
                FROM threads
                WHERE user_id = ?
            """
            params: list[str | int | None] = [context.user_id]
            if created_after is not None:
                comparison = ">" if order == "asc" else "<"
                query += f" AND (created_at, id) {comparison} (?, ?)"
                params.extend((created_after, after))
            query += f" ORDER BY created_at {order}, id {order} LIMIT ?"
            params.append(min(limit + 1, _SQLITE_MAX_INTEGER))
            threads_cursor = conn.execute(query, params).fetchall()
            result = []
            for data in threads_cursor:
                thread = _ThreadData.model_validate_json(data[0]).thread
                result.append(thread)
            next_after = None
            has_more = len(result) > limit
            if has_more:
                result = result[:limit]
                next_after = result[-1].id
            return Page[ThreadMetadata](
                data=result, has_more=has_more, after=next_after
            )

    @_on_worker
    def add_thread_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        if isinstance(item, ClientToolCallItem):
            raise ConflictError("Client tool items require registration and completion")
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id)
            self._require_running_turn(conn, *scope, turn_id)
            self._require_thread(conn, *scope)
            self._insert_item(conn, *scope, item, turn_id=turn_id)

    def _insert_item(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        user_id: str,
        item: ThreadItem,
        *,
        turn_id: str | None = None,
    ) -> None:
        if item.thread_id != thread_id:
            raise ValueError("Item must belong to the requested thread")
        scope = (thread_id, user_id)
        _sqlite_retry.require_writable(conn, scope, turn_id)
        if self._callback_status(conn, *scope, item.id) is not None:
            raise ConflictError("The client tool callback ID is already reserved")
        conn.execute(
            "INSERT INTO items (id, thread_id, user_id, data) VALUES (?, ?, ?, ?)",
            (
                item.id,
                *scope,
                _ItemData(
                    item=item,
                    widget_revision=uuid4().hex
                    if isinstance(item, WidgetItem)
                    else None,
                    form_turn_id=turn_id
                    if isinstance(item, StructuredInputItem)
                    else None,
                ).model_dump_json(),
            ),
        )
        if isinstance(item, UserMessageItem):
            self._record_model_parent(conn, thread_id, user_id, item.id)
            if self._cancel_pending_callbacks(conn, *scope):
                self._settle_empty_wait(conn, scope)

    @_on_worker
    def register_client_tool_call(
        self,
        thread_id: str,
        item: ClientToolCallItem,
        invocation: ClientToolInvocation,
        context: TContext,
    ) -> None:
        validate_client_tool_registration(thread_id, item, invocation)
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id)
            self._require_running_turn(conn, *scope, invocation.turn_id)
            self._insert_item(conn, *scope, item, turn_id=invocation.turn_id)
            try:
                conn.execute(
                    """INSERT INTO client_tool_callbacks
                        (thread_id, user_id, id, status, turn_id, invocation)
                    VALUES (?, ?, ?, 'pending', ?, ?)""",
                    (*scope, item.id, invocation.turn_id, invocation.model_dump_json()),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError(
                    "The thread already has a pending client tool callback"
                ) from exc

    @_on_worker
    def load_client_tool_invocation(
        self, thread_id: str, item_id: str, context: TContext
    ) -> ClientToolInvocation:
        with closing(self._create_connection()) as conn:
            return self._read_invocation(conn, thread_id, context.user_id, item_id)

    @staticmethod
    def _read_invocation(
        conn: sqlite3.Connection, thread_id: str, user_id: str, item_id: str
    ) -> ClientToolInvocation:
        row = conn.execute(
            """SELECT invocation FROM client_tool_callbacks
            WHERE thread_id = ? AND user_id = ? AND id = ?""",
            (thread_id, user_id, item_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("Client tool callback not found")
        return ClientToolInvocation.model_validate_json(row[0])

    @_on_worker
    def save_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        if item.thread_id != thread_id:
            raise ValueError("Item must belong to the requested thread")
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id)
            self._require_running_turn(conn, *scope, turn_id)
            self._require_thread(conn, *scope)
            _sqlite_retry.require_writable(conn, scope, turn_id, item.id)
            current = conn.execute(
                """SELECT json_extract(data, '$.item.type'), json_extract(data, '$.form_turn_id'),
                    json_extract(data, '$.form_successor_id') FROM items
                WHERE thread_id = ? AND user_id = ? AND id = ?""",
                (*scope, item.id),
            ).fetchone()
            if (
                isinstance(item, ClientToolCallItem)
                or (current is not None and current[0] == "client_tool_call")
                or self._callback_status(conn, *scope, item.id) is not None
            ):
                raise ConflictError(
                    "Client tool items require registration and completion"
                )
            if current is not None and current[2] is not None:
                if self._load_item_data(conn, *scope, item.id).item == item:
                    return
                raise ConflictError("Use a new form ID after accepting a submission.")
            form_turn_id = None
            if isinstance(item, StructuredInputItem):
                form_turn_id = turn_id
                if turn_id is None and current is not None:
                    form_turn_id = current[1]
            saved = conn.execute(
                """
                INSERT INTO items (id, thread_id, user_id, data)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET data = excluded.data
                WHERE items.thread_id = excluded.thread_id
                    AND items.user_id = excluded.user_id
                """,
                (
                    item.id,
                    thread_id,
                    context.user_id,
                    _ItemData(
                        item=item,
                        form_turn_id=form_turn_id,
                        widget_revision=uuid4().hex
                        if isinstance(item, WidgetItem)
                        else None,
                    ).model_dump_json(),
                ),
            )
            if not saved.rowcount:
                raise NotFoundError(f"Item {item.id} not found in thread {thread_id}")
            if current is None and isinstance(item, UserMessageItem):
                self._record_model_parent(conn, *scope, item.id)
                if self._cancel_pending_callbacks(conn, *scope):
                    self._settle_empty_wait(conn, scope)
            elif current is not None and current[1] is not None:
                self._settle_empty_wait(conn, scope)

    @staticmethod
    def _callback_status(
        conn: sqlite3.Connection, thread_id: str, user_id: str, item_id: str
    ) -> ClientToolCallbackStatus | None:
        row = conn.execute(
            """SELECT status FROM client_tool_callbacks
            WHERE thread_id = ? AND user_id = ? AND id = ?""",
            (thread_id, user_id, item_id),
        ).fetchone()
        return cast(ClientToolCallbackStatus, row[0]) if row is not None else None

    @_on_worker
    def load_client_tool_status(
        self, thread_id: str, item_id: str, context: TContext
    ) -> ClientToolCallbackStatus:
        with closing(self._create_connection()) as conn:
            status = self._callback_status(conn, thread_id, context.user_id, item_id)
            if status is None:
                raise NotFoundError("Client tool callback not found")
            return status

    @_on_worker
    def cancel_client_tool_call(
        self,
        thread_id: str,
        item_id: str,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._require_running_turn(conn, thread_id, context.user_id, turn_id)
            if self._cancel_pending_callbacks(
                conn, thread_id, context.user_id, item_id, turn_id=turn_id
            ):
                self._settle_empty_wait(conn, (thread_id, context.user_id))

    @staticmethod
    def _cancel_pending_callbacks(
        conn: sqlite3.Connection,
        thread_id: str,
        user_id: str,
        item_id: str | None = None,
        *,
        turn_id: str | None = None,
    ) -> bool:
        changed = conn.execute(
            """UPDATE client_tool_callbacks SET status = 'cancelled'
            WHERE thread_id = ? AND user_id = ? AND status = 'pending'
                AND (? IS NULL OR id = ?) AND (? IS NULL OR turn_id = ?)""",
            (thread_id, user_id, item_id, item_id, turn_id, turn_id),
        )
        return changed.rowcount > 0

    @_on_worker
    def claim_pending_item(
        self,
        thread_id: str,
        expected: StructuredInputItem,
        replacement: StructuredInputItem,
        context: TContext,
        *,
        next_turn_id: str | None = None,
        submission: StructuredInputSubmission | None = None,
    ) -> str | None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            user_id = context.user_id
            require_active_thread(self._load_thread(conn, thread_id, user_id))
            stored = self._load_item_data(conn, thread_id, user_id, expected.id)
            if stored.form_successor_id is not None:
                if stored.item != replacement or stored.form_submission != submission:
                    raise ConflictError("The form already has different answers.")
                return stored.form_successor_id
            self._apply_pending_claim(
                conn,
                thread_id,
                user_id,
                stored,
                expected,
                replacement,
                next_turn_id,
                submission=submission,
            )
            return next_turn_id

    def _apply_pending_claim(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        user_id: str,
        stored: _ItemData,
        expected: PendingTurnItem,
        replacement: PendingTurnItem,
        next_turn_id: str | None,
        *,
        submission: StructuredInputSubmission | None = None,
    ) -> ClientToolInvocation | None:
        scope = (thread_id, user_id)
        params = (expected.id, *scope)
        validate_pending_claim(stored.item, expected, replacement)
        invocation = None
        continuing = isinstance(expected, ClientToolCallItem)
        if isinstance(expected, StructuredInputItem):
            active = conn.execute(
                """SELECT id FROM thread_turns WHERE thread_id = ? AND user_id = ?
                AND is_current = 1 AND state IN (?, ?, ?)""",
                (*scope, TurnState.ACCEPTED, TurnState.RUNNING, TurnState.WAITING),
            ).fetchone()
            continuing = active is not None
            if active is not None and (
                active[0] != stored.form_turn_id
                or _sqlite_execution.wait_reason(conn, (*scope, active[0]))
                is not WaitReason.FORM
            ):
                raise ConflictError("A newer reply is active on this thread")
        else:
            if next_turn_id is None:
                raise ValueError("A client tool claim requires a continuation turn ID")
            claimed = conn.execute(
                """UPDATE client_tool_callbacks SET status = 'completed',
                    invocation = json_set(invocation, '$.continuation_turn_id', ?)
                WHERE id = ? AND thread_id = ? AND user_id = ? AND status = 'pending'
                RETURNING turn_id, invocation""",
                (next_turn_id, *params),
            ).fetchone()
            if claimed is None:
                raise ConflictError("The client tool callback is no longer pending")
            if self._require_current_turn(conn, *scope, claimed[0]) not in (
                TurnState.RUNNING,
                TurnState.WAITING,
            ):
                raise ConflictError(
                    "The client tool callback no longer owns this thread"
                )
            invocation = ClientToolInvocation.model_validate_json(claimed[1])
        conn.execute(
            "UPDATE items SET data = ? WHERE id = ? AND thread_id = ? AND user_id = ?",
            (
                _ItemData(
                    item=replacement,
                    form_successor_id=next_turn_id
                    if isinstance(expected, StructuredInputItem)
                    else None,
                    form_submission=submission,
                ).model_dump_json(),
                *params,
            ),
        )
        if next_turn_id is not None:
            self._set_current_turn(
                conn,
                *scope,
                next_turn_id,
                continuing=continuing,
            )
        else:
            self._settle_empty_wait(conn, scope, answered=True)
        return invocation

    async def claim_client_tool(
        self,
        thread_id: str,
        item_id: str,
        output: Any,
        context: TContext,
        *,
        next_turn_id: str,
    ) -> tuple[ThreadMetadata, ClientToolCallItem, ClientToolInvocation]:
        return await _run_sqlite(
            self._operations,
            partial(
                self._claim_client_tool,
                thread_id,
                item_id,
                output,
                context,
                next_turn_id,
            ),
        )

    def _claim_client_tool(
        self,
        thread_id: str,
        item_id: str,
        output: Any,
        context: TContext,
        next_turn_id: str,
    ) -> tuple[ThreadMetadata, ClientToolCallItem, ClientToolInvocation]:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            user_id = context.user_id
            thread = require_active_thread(self._load_thread(conn, thread_id, user_id))
            status = self._callback_status(conn, thread_id, user_id, item_id)
            if status is None:
                raise NotFoundError("Client tool callback not found")
            if status == "cancelled":
                raise ConflictError("The client tool call was cancelled.")
            stored = self._load_item_data(conn, thread_id, user_id, item_id)
            item = stored.item
            if not isinstance(item, ClientToolCallItem):
                raise InvalidOperationError(
                    "The requested item does not accept a client tool result."
                )

            try:
                canonical_output = json.dumps(output, sort_keys=True, allow_nan=False)
            except (TypeError, ValueError) as error:
                raise InvalidOperationError(
                    "A browser tool must return valid JSON."
                ) from error
            if status == "completed":
                # Compare JSON types as well as values (Python considers True == 1).
                if canonical_output != json.dumps(item.output, sort_keys=True):
                    raise ConflictError("The callback already has a different result.")
                invocation = self._read_invocation(conn, thread_id, user_id, item_id)
                if invocation.continuation_turn_id is None:
                    raise ConflictError("This callback has no recoverable successor.")
                return thread, item, invocation

            completed = item.model_copy(
                update={"output": output, "status": "completed"}
            )
            invocation = self._apply_pending_claim(
                conn, thread_id, user_id, stored, item, completed, next_turn_id
            )
            if invocation is None:
                raise RuntimeError("A client tool claim must return its invocation.")
            return thread, completed, invocation

    @_on_worker
    def load_retry_target(
        self, thread_id: str, item_id: str, context: TContext
    ) -> RetryTarget:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN")
            target, _ = self._retry_target(conn, thread_id, context.user_id, item_id)
            return target

    def _retry_target(
        self, conn: sqlite3.Connection, thread_id: str, user_id: str, item_id: str
    ) -> tuple[RetryTarget, int]:
        scope = (thread_id, user_id)
        row = conn.execute(
            """SELECT data, position FROM items
               WHERE id = ? AND thread_id = ? AND user_id = ? AND """
            + _sqlite_retry.READABLE_ITEM,
            (item_id, *scope),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Item {item_id} not found in thread {thread_id}")
        data, position = row
        item = _ItemData.model_validate_json(data).item
        if not isinstance(item, UserMessageItem):
            raise ConflictError("A retry must start from a user message")
        references = []
        for attachment in item.attachments:
            record = self._load_attachment_record(conn, attachment.id, user_id)
            if (
                not isinstance(record, ReadyAttachment)
                or record.attachment.thread_id != thread_id
                or record.attachment != attachment
            ):
                raise NotFoundError("Attachment is unavailable.")
            references.append(record.file_reference)
        # A later send, retry or completion can win while the converter is
        # awaiting application I/O. Include the owner even before it writes.
        owner = conn.execute(
            """SELECT id, state FROM thread_turns
               WHERE thread_id = ? AND user_id = ? AND is_current = 1""",
            scope,
        ).fetchone()
        head = conn.execute(
            "SELECT MAX(position) FROM items WHERE thread_id = ? AND user_id = ?",
            scope,
        ).fetchone()[0]
        snapshot = json.dumps((scope, position, data, references, owner, head))
        return RetryTarget(item, sha256(snapshot.encode()).hexdigest()), position

    async def begin_retry(
        self, thread_id: str, turn_id: str, context: TContext, *, target: RetryTarget
    ) -> None:
        await _run_sqlite(
            self._operations,
            partial(self._begin_retry, thread_id, turn_id, context, target),
            abandon=partial(self._abandon_accepted_turn, thread_id, turn_id, context),
        )

    def _begin_retry(
        self, thread_id: str, turn_id: str, context: TContext, target: RetryTarget
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = (thread_id, context.user_id)
            current, position = self._retry_target(conn, *scope, target.message.id)
            if current != target:
                raise ConflictError(
                    "The conversation changed while preparing the retry."
                )
            self._set_current_turn(conn, *scope, turn_id)
            _sqlite_retry.stage(conn, scope, target.message.id, position)

    @staticmethod
    def _require_thread(conn: sqlite3.Connection, thread_id: str, user_id: str) -> None:
        row = conn.execute(
            "SELECT 1 FROM threads WHERE id = ? AND user_id = ?", (thread_id, user_id)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Thread {thread_id} not found")

    @staticmethod
    def _load_item_data(
        conn: sqlite3.Connection, thread_id: str, user_id: str, item_id: str
    ) -> _ItemData:
        row = conn.execute(
            "SELECT data FROM items WHERE id = ? AND thread_id = ? AND user_id = ? AND "
            + _sqlite_retry.READABLE_ITEM,
            (item_id, thread_id, user_id),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Item {item_id} not found in thread {thread_id}")
        return _ItemData.model_validate_json(row[0])

    @_on_worker
    def load_widget_for_action(
        self, thread_id: str, item_id: str, context: TContext
    ) -> tuple[WidgetItem, str | None]:
        with closing(self._create_connection()) as conn:
            record = self._load_item_data(conn, thread_id, context.user_id, item_id)
            if not isinstance(record.item, WidgetItem):
                raise InvalidOperationError("A custom action needs a widget sender.")
            return record.item, record.widget_revision

    @_on_worker
    def replace_widget_if_current(
        self,
        thread_id: str,
        item_id: str,
        widget: WidgetRoot,
        context: TContext,
        *,
        expected_revision: str | None,
        turn_id: str | None = None,
    ) -> tuple[WidgetItem, str]:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._require_running_turn(conn, thread_id, context.user_id, turn_id)
            if turn_id is None:
                require_active_thread(
                    self._load_thread(conn, thread_id, context.user_id)
                )
            _sqlite_retry.require_writable(
                conn, (thread_id, context.user_id), turn_id, item_id
            )
            record = self._load_item_data(conn, thread_id, context.user_id, item_id)
            if (
                not isinstance(record.item, WidgetItem)
                or record.widget_revision != expected_revision
            ):
                raise ConflictError("The widget changed while the action was running.")
            item = record.item.model_copy(update={"widget": widget})
            revision = uuid4().hex
            conn.execute(
                "UPDATE items SET data = ? WHERE id = ? AND thread_id = ? AND user_id = ?",
                (
                    _ItemData(item=item, widget_revision=revision).model_dump_json(),
                    item_id,
                    thread_id,
                    context.user_id,
                ),
            )
            return item, revision

    @_on_worker
    def load_item(self, thread_id: str, item_id: str, context: TContext) -> ThreadItem:
        with closing(self._create_connection()) as conn:
            return self._load_item_data(conn, thread_id, context.user_id, item_id).item

    @_on_worker
    def delete_thread(self, thread_id: str, context: TContext) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            require_active_thread(self._load_thread(conn, thread_id, context.user_id))
            conn.execute(
                "DELETE FROM threads WHERE id = ? AND user_id = ?",
                (thread_id, context.user_id),
            )

    async def delete_thread_item(
        self,
        thread_id: str,
        item_id: str,
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        await self.delete_thread_items(thread_id, (item_id,), context, turn_id=turn_id)

    @_on_worker
    def delete_thread_items(
        self,
        thread_id: str,
        item_ids: tuple[str, ...],
        context: TContext,
        *,
        turn_id: str | None = None,
    ) -> None:
        with closing(self._create_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._require_running_turn(conn, thread_id, context.user_id, turn_id)
            for item_id in item_ids:
                _sqlite_retry.require_writable(
                    conn, (thread_id, context.user_id), turn_id, item_id, deleting=True
                )
                self._cancel_pending_callbacks(
                    conn, thread_id, context.user_id, item_id
                )
                conn.execute(
                    "DELETE FROM items WHERE id = ? AND thread_id = ? AND user_id = ?",
                    (item_id, thread_id, context.user_id),
                )
            if turn_id is None and item_ids:
                self._settle_empty_wait(conn, (thread_id, context.user_id))
