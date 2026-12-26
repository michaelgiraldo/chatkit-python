"""Execution lineage. The caller owns the SQLite transaction and scope."""

import sqlite3
from datetime import datetime

from .errors import ConflictError, NotFoundError
from .execution import (
    EffectOutcome,
    EffectReceipt,
    ExecutionStatus,
    OperationBinding,
    OperationReceipt,
    WaitReason,
)
from .turns import TurnState

type Scope = tuple[str, str, str]


def create_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS execution_attempts (
            thread_id TEXT NOT NULL, user_id TEXT NOT NULL, turn_id TEXT NOT NULL,
            execution_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision >= 0),
            started_at TEXT, local_tool_starts INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(thread_id, user_id, turn_id),
            UNIQUE(thread_id, user_id, execution_id, revision),
            FOREIGN KEY(thread_id, user_id, turn_id)
                REFERENCES thread_turns(thread_id, user_id, id) ON DELETE CASCADE
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS execution_effects (
            thread_id TEXT NOT NULL, user_id TEXT NOT NULL, turn_id TEXT NOT NULL,
            key_digest TEXT NOT NULL, effect_id TEXT NOT NULL UNIQUE,
            outcome TEXT NOT NULL CHECK (outcome IN ('unknown','applied','not_applied')),
            PRIMARY KEY(thread_id, user_id, key_digest),
            FOREIGN KEY(thread_id, user_id, turn_id)
                REFERENCES execution_attempts(thread_id, user_id, turn_id) ON DELETE CASCADE
        )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS effects_by_attempt
        ON execution_effects(thread_id, user_id, turn_id)""")
    # Older stores lack reliable lineage for all forms. Treat each old turn
    # as its own root instead of inferring parents from transcript order.
    conn.execute("""
        INSERT INTO execution_attempts(thread_id, user_id, turn_id, execution_id, revision)
        SELECT thread_id, user_id, id, id, 0 FROM thread_turns WHERE true
        ON CONFLICT(thread_id, user_id, turn_id) DO NOTHING""")


def create_requests_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS execution_requests (
            user_id TEXT NOT NULL, key_digest TEXT NOT NULL, payload_digest TEXT NOT NULL,
            thread_id TEXT NOT NULL, turn_id TEXT NOT NULL,
            PRIMARY KEY(user_id, key_digest),
            FOREIGN KEY(thread_id, user_id, turn_id)
                REFERENCES thread_turns(thread_id, user_id, id) ON DELETE CASCADE
        )""")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS requests_by_turn
        ON execution_requests(thread_id, user_id, turn_id)""")


def lookup_request(
    conn: sqlite3.Connection, user_id: str, binding: OperationBinding
) -> OperationReceipt | None:
    row = conn.execute(
        """SELECT r.payload_digest, t.thread_id, t.id, t.state
           FROM execution_requests r JOIN thread_turns t
           ON (r.thread_id,r.user_id,r.turn_id)=(t.thread_id,t.user_id,t.id)
           WHERE r.user_id=? AND r.key_digest=?""",
        (user_id, binding.key_digest),
    ).fetchone()
    if row is None:
        return None
    digest, thread_id, turn_id, state = row
    if digest != binding.payload_digest:
        raise ConflictError("The operation key belongs to another request.")
    return OperationReceipt(thread_id, turn_id, TurnState(state))


def admit(conn: sqlite3.Connection, scope: Scope, parent: str | None) -> None:
    execution_id, revision = scope[2], 0
    if parent is not None:
        execution_id, revision = conn.execute(
            """
            SELECT execution_id, revision + 1 FROM execution_attempts
            WHERE thread_id=? AND user_id=? AND turn_id=?""",
            (*scope[:2], parent),
        ).fetchone()
    conn.execute(
        """
        INSERT INTO execution_attempts(thread_id,user_id,turn_id,execution_id,revision)
        VALUES(?,?,?,?,?)""",
        (*scope, execution_id, revision),
    )


def wait_reason(conn: sqlite3.Connection, scope: Scope) -> WaitReason | None:
    row = conn.execute(
        """
        SELECT 'approval' FROM approval_checkpoints
            WHERE thread_id=? AND user_id=? AND turn_id=?
        UNION ALL
        SELECT 'client_tool' FROM client_tool_callbacks
            WHERE thread_id=? AND user_id=? AND turn_id=? AND status='pending'
        UNION ALL
        SELECT 'form' FROM items WHERE thread_id=? AND user_id=?
            AND json_extract(data, '$.form_turn_id')=?
            AND json_extract(data, '$.item.status')='pending'
        LIMIT 1""",
        scope * 3,
    ).fetchone()
    return WaitReason(row[0]) if row else None


def status(conn: sqlite3.Connection, scope: Scope) -> ExecutionStatus:
    row = conn.execute(
        """
        SELECT a.execution_id,a.revision,t.state,t.is_current,a.started_at,a.local_tool_starts
        FROM execution_attempts a JOIN thread_turns t
            ON (a.thread_id,a.user_id,a.turn_id)=(t.thread_id,t.user_id,t.id)
        WHERE a.thread_id=? AND a.user_id=? AND a.turn_id=?""",
        scope,
    ).fetchone()
    if row is None:
        raise NotFoundError("Turn not found")
    execution, revision, state, current, started, count = row
    return ExecutionStatus(
        execution_id=execution,
        revision=revision,
        turn_id=scope[2],
        state=TurnState(state),
        current=bool(current),
        wait=wait_reason(conn, scope)
        if current and state == TurnState.WAITING
        else None,
        started_at=datetime.fromisoformat(started) if started else None,
        local_tool_starts=count,
        effects=tuple(
            EffectReceipt(effect_id, attempt_id, EffectOutcome(outcome))
            for effect_id, attempt_id, outcome in conn.execute(
                """SELECT e.effect_id,e.turn_id,e.outcome FROM execution_effects e
                JOIN execution_attempts a USING(thread_id,user_id,turn_id)
                WHERE a.thread_id=? AND a.user_id=? AND a.execution_id=?
                ORDER BY a.revision, e.rowid""",
                (*scope[:2], execution),
            )
        ),
    )
