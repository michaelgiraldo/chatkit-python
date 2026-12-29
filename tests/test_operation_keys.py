"""One scoped admission per logical send, even after a competing writer wins."""

import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel, assistant_message
from anyio import CancelScope
from pydantic import BaseModel, Field

from tests._types import RequestContext
from tests.helpers.mock_store import seed_thread
from tests.helpers.storage_contract import make_thread
from tests.test_native_history import OWNER, message, run
from turnspan.actions import IncomingAction
from turnspan.errors import ConflictError, InvalidOperationError
from turnspan.models import UserMessageTagContent
from turnspan.operations import (
    AddUserMessage,
    CreateThread,
    ReadThread,
    RetryResponse,
    StreamWidgetAction,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TextReply, TurnState


def worker(path: Path, model=None, **kw):
    return Server(
        Agent(name="Example", model=model or ScriptedModel([])),
        store=SQLiteThreadStore[RequestContext](path),
        run_config=RunConfig(tracing_disabled=True),
        **kw,
    )


def widget(payload: Any) -> StreamWidgetAction:
    return StreamWidgetAction(
        thread_id="thread", action=IncomingAction(type="save", payload=payload)
    )


async def submit(server: Server, request, key: str | None = "one", caller=OWNER):
    stream = await server.execute(request, caller, operation_key=key)
    assert isinstance(stream, StreamingResult)
    return stream


@pytest.mark.parametrize("kind", ["create", "message", "action"])
async def test_concurrent_admission_and_replay_after_restart(
    tmp_path: Path, kind: str, monkeypatch
):
    path = tmp_path / "requests.db"
    calls = []

    async def save(turn):
        calls.append(turn.id)
        yield TextReply("Saved")

    model = ScriptedModel([[assistant_message("Done")]])
    servers = [worker(path, model, stream_actions={"save": save}) for _ in range(4)]
    if kind != "create":
        await seed_thread(servers[0].store, make_thread("thread"), OWNER)
    request = {
        "create": CreateThread(input=message("First")),
        "message": AddUserMessage(thread_id="thread", input=message("Second")),
        "action": widget({"a": True, "b": 1}),
    }[kind]

    # All readers observe the key as absent before anyone writes.
    barrier = asyncio.Barrier(len(servers))

    async def miss(*args):
        await barrier.wait()

    for server in servers:
        monkeypatch.setattr(server.store, "load_operation", miss)
    async with asyncio.timeout(10):
        streams = await asyncio.gather(*(submit(s, request) for s in servers))
    (owner,) = [s for s in streams if not s.replayed]
    assert owner.thread_id and owner.turn_id
    assert len({s.request_id for s in streams}) == len(servers)
    for duplicate in streams:
        if duplicate is not owner:
            assert (duplicate.thread_id, duplicate.turn_id) == (
                owner.thread_id,
                owner.turn_id,
            )
            assert not await run(duplicate, TurnState.ACCEPTED)
            await duplicate.aclose()

    reopened = worker(
        path,
        prepare_user_message=AsyncMock(side_effect=AssertionError("Already saved")),
    )
    # Closing an unread duplicate cannot settle the original writer.
    async with owner:
        await anext(owner)
        duplicate = await submit(reopened, request)
        assert duplicate.replayed and duplicate.final_state is TurnState.RUNNING
        await duplicate.aclose()
        await run(owner)
    replay = await submit(reopened, request)
    assert replay.replayed and replay.turn_id == owner.turn_id
    assert not await run(replay)
    assert (len(calls), len(model.calls)) == ((1, 0) if kind == "action" else (0, 1))
    items = await reopened.store.load_thread_items(
        owner.thread_id, None, 10, "asc", OWNER
    )
    assert len(items.data) == (1 if kind == "action" else 2)


async def test_key_binds_command_thread_and_canonical_payload(tmp_path: Path):
    path = tmp_path / "payload.db"
    reports = []
    server = worker(
        path, stream_actions={"save": AsyncMock()}, on_request_finished=reports.append
    )
    await seed_thread(server.store, make_thread("thread"), OWNER)
    key = "private-operation-key"
    request = widget({"sensitive": [1, False], "b": True})
    first = await submit(server, request, key)
    assert first.turn_id
    await first.aclose()
    replay = await submit(server, widget({"b": True, "sensitive": [1, False]}), key)
    assert replay.replayed and not await run(replay, TurnState.ABANDONED)

    for changed in [
        widget({"sensitive": [True, 0], "b": True}),
        request.model_copy(update={"thread_id": "different"}),
        request.model_copy(update={"item_id": "different"}),
        CreateThread(input=message("sensitive")),
        AddUserMessage(thread_id="thread", input=message("sensitive")),
    ]:
        with pytest.raises(ConflictError) as exc:
            await submit(server, changed, key)
        assert key not in str(exc.value) and "sensitive" not in str(exc.value)
    with closing(sqlite3.connect(path)) as db:
        (row,) = db.execute("SELECT * FROM execution_requests").fetchall()
    assert key not in repr((row, reports)) and "sensitive" not in repr((row, reports))


async def test_keys_are_user_scoped_and_deleted_with_thread(tmp_path: Path):
    path = tmp_path / "scopes.db"
    server = worker(path)
    other = RequestContext(user_id="other")
    request = CreateThread(input=message("First"))
    first = await submit(server, request)
    second = await submit(server, request, caller=other)
    assert first.thread_id and second.thread_id and first.thread_id != second.thread_id
    await first.aclose()
    await second.aclose()
    await server.store.delete_thread(first.thread_id, OWNER)
    new = await submit(server, request)
    assert not new.replayed and new.thread_id != first.thread_id
    await new.aclose()
    other_replay = await submit(server, request, caller=other)
    assert other_replay.replayed and other_replay.thread_id == second.thread_id
    await other_replay.aclose()


@pytest.mark.parametrize("duplicate", [False, True])
@pytest.mark.parametrize("cancellation", ["asyncio", "anyio"])
async def test_cancel_after_commit_can_only_abandon_the_winner(
    tmp_path: Path, monkeypatch, duplicate: bool, cancellation: str
):
    path = tmp_path / "cancellation.db"
    server = worker(path)
    request = CreateThread(input=message("First"))
    original = await submit(server, request) if duplicate else None
    store = server.store
    assert isinstance(store, SQLiteThreadStore)
    monkeypatch.setattr(store, "load_operation", AsyncMock(return_value=None))
    committed = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    write = store._begin_turn

    def hold(*args, **kwargs):
        result = write(*args, **kwargs)
        loop.call_soon_threadsafe(committed.set)
        assert release.wait(10)
        return result

    monkeypatch.setattr(store, "_begin_turn", hold)
    scope = CancelScope()

    async def contender():
        with scope:
            await submit(server, request)
            pytest.fail("Cancelled admission returned a live stream")

    attempt = asyncio.create_task(contender())
    try:
        async with asyncio.timeout(10):
            await committed.wait()
            if cancellation == "anyio":
                scope.cancel()
            else:
                attempt.cancel()
                await asyncio.sleep(0)
                attempt.cancel()
            await asyncio.sleep(0)
            assert not attempt.done()
    finally:
        release.set()
    if cancellation == "anyio":
        await attempt
        assert scope.cancelled_caught
    else:
        with pytest.raises(asyncio.CancelledError):
            await attempt
    replay = await submit(worker(path), request)
    assert replay.replayed
    if original:
        assert original.turn_id == replay.turn_id
        assert replay.final_state is TurnState.ACCEPTED
        await original.aclose()
    else:
        assert replay.final_state is TurnState.ABANDONED
    await replay.aclose()


@pytest.mark.parametrize(
    "request_factory",
    [
        lambda: widget({1: "private"}),
        lambda: widget(float("nan")),
        lambda: widget(b"bytes"),
        lambda: ReadThread(thread_id="missing"),
        lambda: RetryResponse(thread_id="missing", item_id="id"),
    ],
)
async def test_unsupported_payloads_and_operations_are_rejected(
    tmp_path: Path, request_factory
):
    with pytest.raises(InvalidOperationError):
        await submit(worker(tmp_path / "invalid.db"), request_factory())


@pytest.mark.parametrize("kind", ["widget", "create", "message"])
async def test_keyed_json_cannot_hide_fields(tmp_path: Path, kind: str):
    class Choice(BaseModel):
        account: int = Field(exclude=True)

    payload = {"choices": [Choice(account=1)]}
    data = message("Select")
    data.content.append(UserMessageTagContent(id="id", text="tag", data=payload))
    operation = {
        "widget": widget(payload),
        "create": CreateThread(input=data),
        "message": AddUserMessage(thread_id="thread", input=data),
    }[kind]
    with pytest.raises(InvalidOperationError):
        await submit(worker(tmp_path / "invalid.db"), operation)


@pytest.mark.parametrize("key", ["", "  ", "x" * 257, 3])
async def test_invalid_keys_are_rejected(tmp_path: Path, key):
    with pytest.raises(InvalidOperationError):
        await submit(
            worker(tmp_path / "invalid.db"), CreateThread(input=message("Hello")), key
        )


async def test_key_rolls_back_with_failed_admission(tmp_path: Path):
    path = tmp_path / "failure.db"
    server = worker(path)
    request = CreateThread(input=message("First"))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER fail_admission AFTER INSERT ON execution_requests
            BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        await submit(server, request)
    with closing(sqlite3.connect(path)) as db, db:
        assert not db.execute("SELECT * FROM threads").fetchall()
        assert not db.execute("SELECT * FROM execution_requests").fetchall()
        db.execute("DROP TRIGGER fail_admission")
    stream = await submit(server, request)
    assert not stream.replayed
    await stream.aclose()


async def test_changed_input_at_commit_cannot_replace_winning_request(
    tmp_path: Path, monkeypatch
):
    path = tmp_path / "conflict.db"
    server = worker(path)
    peer = worker(path)
    first = await submit(server, CreateThread(input=message("First")))
    # Simulate a stale preflight read immediately before the winner committed.
    monkeypatch.setattr(peer.store, "load_operation", AsyncMock(return_value=None))
    with pytest.raises(ConflictError):
        await submit(peer, CreateThread(input=message("Changed")))
    assert first.thread_id and first.turn_id
    assert (
        await peer.store.load_turn_state(first.thread_id, first.turn_id, OWNER)
        is TurnState.ACCEPTED
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM threads").fetchone() == (1,)
    await first.aclose()


async def test_replaying_a_superseded_message_preserves_the_new_owner(tmp_path: Path):
    path = tmp_path / "superseded.db"
    server = worker(path)
    await seed_thread(server.store, make_thread("thread"), OWNER)
    operation = AddUserMessage(thread_id="thread", input=message("Hello"))
    first = await submit(server, operation)
    next_message = await submit(server, operation, "two")
    replay = await submit(worker(path), operation)
    assert replay.replayed and replay.turn_id == first.turn_id
    assert not await run(replay, TurnState.SUPERSEDED)
    assert next_message.turn_id and next_message.turn_id != first.turn_id
    await server.store.require_current_turn("thread", next_message.turn_id, OWNER)
    await first.aclose()
    await next_message.aclose()


async def test_caller_cannot_change_action_during_lookup(tmp_path: Path, monkeypatch):
    request = widget({"value": "original"})
    seen = []

    async def save(turn):
        seen.append(turn.input.action.payload)
        yield TextReply("Saved")

    server = worker(tmp_path / "mutable.db", stream_actions={"save": save})
    await seed_thread(server.store, make_thread("thread"), OWNER)

    async def change(*args):
        request.action.payload["value"] = "changed"

    monkeypatch.setattr(server.store, "load_operation", change)
    await run(await submit(server, request))
    assert seen == [{"value": "original"}]
