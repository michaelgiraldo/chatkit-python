"""Admission order must survive delayed preparation, retries and restarts."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel, assistant_message

from tests._types import RequestContext
from tests.test_native_history import OWNER, message, run
from turnspan.models import AssistantMessageItem, UserMessageItem
from turnspan.operations import AddUserMessage, CreateThread, RetryResponse
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore


def restore_v2_layout(path: Path) -> None:
    # Recreate the Turnspan 15 table and its index, leaving the real exchange
    # and parent rows in place. Keep gaps in the old SQLite row IDs.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = OFF")
        db.executescript("""
            CREATE TABLE v2_items (
                id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, user_id TEXT NOT NULL,
                created_at TEXT NOT NULL, data TEXT NOT NULL,
                FOREIGN KEY (thread_id, user_id) REFERENCES threads (id, user_id)
                ON DELETE CASCADE
            );
            INSERT INTO v2_items (rowid, id, thread_id, user_id, created_at, data)
            SELECT 2 * position, id, thread_id, user_id, json_extract(data, '$.item.created_at'), data
            FROM items;
            DROP TABLE items;
            ALTER TABLE v2_items RENAME TO items;
            CREATE INDEX items_by_thread ON items (thread_id, user_id, created_at, id);
            PRAGMA user_version = 2;
        """)


@pytest.mark.parametrize("migrate", [True, False])
@pytest.mark.parametrize("retry_first", [True, False])
async def test_retry_after_overlapping_preparation(
    tmp_path: Path, retry_first: bool, migrate: bool
):
    path = tmp_path / "order.db"
    preparing, release = asyncio.Event(), asyncio.Event()

    async def prepare(thread, item, context):
        if item.content[0].text == "slow":
            preparing.set()
            await release.wait()
        return item

    def reopen(model):
        return Server(
            Agent(name="test", model=model),
            store=SQLiteThreadStore[RequestContext](path),
            prepare_user_message=prepare,
            run_config=RunConfig(tracing_disabled=True),
        )

    server = reopen(
        ScriptedModel([
            [assistant_message("welcome")],
            [assistant_message("first answer")],
            [assistant_message("second answer")],
        ])
    )
    start = await server.execute(CreateThread(input=message("intro")), OWNER)
    assert isinstance(start, StreamingResult) and start.thread_id
    await run(start)
    thread_id = start.thread_id

    async def ask(text: str) -> str:
        stream = await server.execute(
            AddUserMessage(thread_id=thread_id, input=message(text)), OWNER
        )
        assert isinstance(stream, StreamingResult)
        events = await run(stream)
        return next(
            e.item.id
            for e in events
            if e.type == "thread.item.done" and isinstance(e.item, UserMessageItem)
        )

    async with asyncio.TaskGroup() as group:
        second = group.create_task(ask("slow"))
        await asyncio.wait_for(preparing.wait(), timeout=5)
        first_id = await ask("fast")
        release.set()
    second_id = second.result()
    if migrate:
        restore_v2_layout(path)
    server = reopen(model := ScriptedModel([[assistant_message("replacement")]]))

    async def transcript():
        page = await server.store.load_thread_items(thread_id, None, 10, "asc", OWNER)
        return [
            i.content[0].text
            for i in page.data
            if isinstance(i, (UserMessageItem, AssistantMessageItem))
        ]

    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("VACUUM")
    before = await transcript()
    retry = await server.execute(
        RetryResponse(
            thread_id=thread_id, item_id=first_id if retry_first else second_id
        ),
        OWNER,
    )
    assert isinstance(retry, StreamingResult)
    await run(retry)
    retained = ["intro", "welcome", "fast"]
    if not retry_first:
        retained += ["first answer", "slow"]
    assert await transcript() == [*retained, "replacement"]
    assert before == [
        "intro",
        "welcome",
        "fast",
        "first answer",
        "slow",
        "second answer",
    ]
    history = json.dumps(model.calls[0].input)
    assert all(part in history for part in retained)
    assert ("first answer" in history) is (not retry_first)
    assert "second answer" not in history
