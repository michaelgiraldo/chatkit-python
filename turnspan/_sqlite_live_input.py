"""Persist SDK-owned live input fields inside a scoped turn transaction."""

import sqlite3
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from agents.run_input_queue import RemoteRunInputQueue

if TYPE_CHECKING:
    from .sqlite import SQLiteThreadStore


def create_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS live_input_fields (
            thread_id TEXT NOT NULL, user_id TEXT NOT NULL, turn_id TEXT NOT NULL,
            field TEXT NOT NULL, value BLOB NOT NULL,
            PRIMARY KEY(thread_id, user_id, turn_id, field),
            FOREIGN KEY(thread_id, user_id, turn_id)
                REFERENCES thread_turns(thread_id, user_id, id) ON DELETE CASCADE
        ) WITHOUT ROWID""")


class LiveInputQueue(RemoteRunInputQueue):
    """SQLite handles isolation. The SDK owns the field format and message lifecycle."""

    def __init__(
        self,
        store: SQLiteThreadStore[Any],
        scope: tuple[str, str, str],
        *,
        producer: bool,
    ) -> None:
        super().__init__(poll_interval=0.1)
        self._store = store
        self._scope = scope
        self._producer = producer

    async def read_fields(self, names: Sequence[str]) -> dict[str, bytes]:
        fields = tuple(names)

        def read(conn: sqlite3.Connection) -> dict[str, bytes]:
            marks = ",".join("?" for _ in fields)
            return dict(
                conn.execute(
                    f"""SELECT field, value FROM live_input_fields
                    WHERE thread_id=? AND user_id=? AND turn_id=?
                      AND field IN ({marks})""",
                    (*self._scope, *fields),
                )
            )

        return await self._store._live_input_transaction(
            self._scope, read, producer=self._producer, write=False
        )

    async def commit(
        self,
        expected_head: bytes | None,
        changes: Mapping[str, bytes | None],
        *,
        notify: bool,
    ) -> bool:
        # Polling handles notification. Snapshot the patch before crossing threads.
        patch = tuple(changes.items())

        def apply(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                """SELECT value FROM live_input_fields
                   WHERE thread_id=? AND user_id=? AND turn_id=? AND field='head'""",
                self._scope,
            ).fetchone()
            if (row[0] if row else None) != expected_head:
                return False
            conn.executemany(
                """INSERT INTO live_input_fields (thread_id,user_id,turn_id,field,value)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(thread_id,user_id,turn_id,field)
                   DO UPDATE SET value=excluded.value""",
                (
                    (*self._scope, key, value)
                    for key, value in patch
                    if value is not None
                ),
            )
            conn.executemany(
                """DELETE FROM live_input_fields
                   WHERE thread_id=? AND user_id=? AND turn_id=? AND field=?""",
                ((*self._scope, key) for key, value in patch if value is None),
            )
            return True

        return await self._store._live_input_transaction(
            self._scope, apply, producer=self._producer, write=True
        )
