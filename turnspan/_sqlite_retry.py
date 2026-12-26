"""Retry branch boundaries. All writes use the caller's ownership transaction."""

import sqlite3

from .errors import ConflictError

type Scope = tuple[str, str]

# A provisional reply can stream, but paginated and direct history still show
# the published branch. Forms and browser calls have to survive a reload so that
# the visitor can continue the retry. Apply the same rule to the page cursor.
_PUBLISHED = """NOT EXISTS (
    SELECT 1 FROM retry_candidates AS r
    WHERE r.thread_id = items.thread_id AND r.user_id = items.user_id
      AND items.position > r.item_head
)"""
_CONTROL = (
    "json_extract(data, '$.item.type') IN ('client_tool_call', 'structured_input')"
)
# Direct claims need completed inputs for replay. History pages only need
# outstanding requests while the replacement is provisional.
READABLE_ITEM = f"({_PUBLISHED} OR {_CONTROL})"
PAGE_ITEM = f"({_PUBLISHED} OR ({_CONTROL} AND json_extract(data, '$.item.status') = 'pending'))"


def create_schema(conn: sqlite3.Connection) -> None:
    # There is exactly one current writer per owner/thread. Its continuation
    # inherits the candidate. Positions never change or get reused, even when
    # the last row has been deleted and the database vacuumed.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS retry_candidates (
            thread_id TEXT NOT NULL, user_id TEXT NOT NULL,
            anchor INTEGER NOT NULL, item_head INTEGER NOT NULL,
            parent INTEGER NOT NULL, exchange_head INTEGER NOT NULL,
            PRIMARY KEY (thread_id, user_id),
            FOREIGN KEY (thread_id, user_id) REFERENCES threads (id, user_id)
                ON DELETE CASCADE
        )"""
    )


def stage(
    conn: sqlite3.Connection, scope: Scope, message_id: str, position: int
) -> None:
    # Messages from schema 1 predate private model history.
    conn.execute(
        """INSERT INTO retry_candidates
            (thread_id, user_id, anchor, item_head, parent, exchange_head)
            VALUES (?, ?, ?,
                (SELECT MAX(position) FROM items WHERE thread_id = ? AND user_id = ?),
                COALESCE((SELECT parent_sequence FROM model_message_parents
                          WHERE message_id = ?), 0),
                (SELECT COALESCE(MAX(sequence), 0) FROM model_exchanges
                 WHERE thread_id = ? AND user_id = ?))""",
        (*scope, position, *scope, message_id, *scope),
    )


def require_writable(
    conn: sqlite3.Connection,
    scope: Scope,
    turn_id: str | None,
    item_id: str | None = None,
    *,
    deleting: bool = False,
) -> None:
    """Only the running writer can append or edit its own provisional items."""
    if turn_id is not None and item_id is None:
        return
    locked = conn.execute(
        """SELECT 1 FROM retry_candidates AS r
           WHERE thread_id = ? AND user_id = ? AND (
               ? IS NULL OR EXISTS (
                   SELECT 1 FROM items
                   WHERE thread_id = r.thread_id AND user_id = r.user_id
                     AND id = ? AND position <= r.item_head
               )
           )""",
        (*scope, turn_id, item_id),
    ).fetchone()
    if locked and deleting and turn_id is None:
        # Outside a run the caller can withdraw an outstanding retry input,
        # never a published item or a provisional reply.
        if conn.execute(
            f"""SELECT 1 FROM items AS i
                JOIN retry_candidates AS r USING(thread_id, user_id)
                JOIN thread_turns AS t USING(thread_id, user_id)
                WHERE i.thread_id=? AND i.user_id=? AND i.id=?
                  AND i.position > r.item_head AND t.is_current=1 AND t.state='waiting'
                  AND {_CONTROL} AND json_extract(i.data, '$.item.status')='pending'""",
            (*scope, item_id),
        ).fetchone():
            return
    if locked:
        raise ConflictError("Cannot change published items while a retry is pending.")


def settle(conn: sqlite3.Connection, scope: Scope, *, publish: bool) -> None:
    """Drop the old suffix on success or only provisional rows on failure."""
    row = conn.execute(
        """DELETE FROM retry_candidates WHERE thread_id = ? AND user_id = ?
           RETURNING anchor, item_head, parent, exchange_head""",
        scope,
    ).fetchone()
    if row is None:
        return
    anchor, item_head, parent, exchange_head = row
    if publish:
        conn.execute(
            """DELETE FROM items WHERE thread_id = ? AND user_id = ?
               AND position > ? AND position <= ?""",
            (*scope, anchor, item_head),
        )
        conn.execute(
            """DELETE FROM model_exchanges WHERE thread_id = ? AND user_id = ?
               AND sequence > ? AND sequence <= ?""",
            (*scope, parent, exchange_head),
        )
    else:
        conn.execute(
            "DELETE FROM items WHERE thread_id = ? AND user_id = ? AND position > ?",
            (*scope, item_head),
        )
        conn.execute(
            """DELETE FROM model_exchanges WHERE thread_id = ? AND user_id = ?
               AND sequence > ?""",
            (*scope, exchange_head),
        )
