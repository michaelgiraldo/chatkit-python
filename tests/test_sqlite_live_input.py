"""A queue belongs to a single turn, even across worker restarts."""

import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest
from agents.exceptions import UserError

from tests._types import RequestContext
from turnspan import _sqlite_live_input
from turnspan.errors import ConflictError, NotFoundError
from turnspan.models import ClosedStatus, LockedStatus, ThreadMetadata
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState

OWNER = RequestContext(user_id="owner")
OTHER = RequestContext(user_id="other")


async def start(path: Path, thread: str = "thread", context: RequestContext = OWNER):
    store = SQLiteThreadStore[RequestContext](path)
    await store.begin_turn(
        thread,
        "run",
        context,
        create_thread=ThreadMetadata(id=thread, created_at=datetime.now(UTC)),
    )
    await store.start_turn(thread, "run", context)
    return store


async def test_opaque_patches_compete_and_roll_back_as_one_unit(tmp_path: Path):
    path = tmp_path / "queue.db"
    store = await start(path)
    peer = SQLiteThreadStore[RequestContext](path)
    left, right = [
        worker.live_input_queue("thread", "run", OWNER, producer=True)
        for worker in (store, peer)
    ]
    assert await left.read_fields(["head"]) == {}
    assert await left.commit(
        None, {"head": b"", "keep": b"\x00\xff", "old": b"v"}, notify=False
    )
    assert not await right.commit(None, {"head": b"lost"}, notify=False)
    results = await asyncio.gather(
        *(
            queue.commit(
                b"", {"head": value, "winner": value, "old": None}, notify=True
            )
            for queue, value in ((left, b"A"), (right, b"B"))
        )
    )
    assert results.count(True) == 1
    winner = b"A" if results[0] else b"B"
    expected = {"head": winner, "winner": winner, "keep": b"\x00\xff"}
    fields = [*expected, "old", "missing"]
    assert await left.read_fields(fields) == expected
    assert await right.read_fields(["keep"]) == {"keep": b"\x00\xff"}
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("""CREATE TRIGGER reject_field BEFORE INSERT ON live_input_fields
                        WHEN NEW.field='fail' BEGIN SELECT RAISE(ABORT,'stopped'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="stopped"):
        await left.commit(
            winner, {"head": b"changed", "winner": b"X", "fail": b"x"}, notify=False
        )
    assert await right.read_fields(fields) == expected


async def test_separate_workers_share_sdk_order_and_deduplication(tmp_path: Path):
    path = tmp_path / "sharing.db"
    store = await start(path)
    send = store.live_input_queue("thread", "run", OWNER, producer=True)
    other = SQLiteThreadStore[RequestContext](path).live_input_queue(
        "thread", "run", OWNER, producer=True
    )
    await send.add_input("first", message_id="one")
    await other.steer("second", message_id="two")
    assert await other.add_input("first", message_id="one") == "one"
    with pytest.raises(UserError):
        await send.add_input("changed", message_id="two")
    receiver = SQLiteThreadStore[RequestContext](path).live_input_queue(
        "thread", "run", OWNER, producer=False
    )
    assert [
        (item.sequence, item.kind, item.text)
        for item in await receiver.get_pending_input()
    ] == [(1, "input", "first"), (2, "steer", "second")]
    await receiver.confirm_transfer(["one"])
    assert await send.add_input("first", message_id="one") == "one"
    assert [item.id for item in await receiver.get_pending_input()] == ["two"]


async def test_scope_isolation_and_delete_cascade(tmp_path: Path):
    path = tmp_path / "scopes.db"
    store = await start(path)
    await start(path, "second")
    await start(path, "third", OTHER)
    producer = store.live_input_queue("thread", "run", OWNER, producer=True)
    consumer = store.live_input_queue("thread", "run", OWNER, producer=False)
    await producer.add_input("private", message_id="one")
    for mode in (False, True):
        wrong = store.live_input_queue("thread", "run", OTHER, producer=mode)
        with pytest.raises(NotFoundError):
            await wrong.read_fields(["head"])
        with pytest.raises(NotFoundError):
            await wrong.commit(None, {"head": b"wrong"}, notify=False)
    for thread, context in (("second", OWNER), ("third", OTHER)):
        isolated = store.live_input_queue(thread, "run", context, producer=True)
        assert await isolated.get_pending_input() == []
        await isolated.steer("different", message_id="one")
    await store.delete_thread("thread", OWNER)
    for queue in (producer, consumer):
        with pytest.raises(NotFoundError):
            await queue.read_fields(["head"])
        with pytest.raises(NotFoundError):
            await queue.commit(None, {"head": b"deleted"}, notify=False)
    with closing(sqlite3.connect(path)) as conn:
        assert sorted(
            conn.execute("SELECT DISTINCT thread_id FROM live_input_fields")
        ) == [("second",), ("third",)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("change", ["supersede", "finish", "lock", "close"])
async def test_stale_producer_cannot_commit_but_consumer_can_settle(
    tmp_path: Path, change: str
):
    path = tmp_path / "settle.db"
    store = await start(path)
    peer = SQLiteThreadStore[RequestContext](path)
    send = store.live_input_queue("thread", "run", OWNER, producer=True)
    receive = peer.live_input_queue("thread", "run", OWNER, producer=False)
    async with receive.consumer():
        await send.steer("change", message_id="one")
        head = (await send.read_fields(["head"]))["head"]
        if change == "supersede":
            await peer.begin_turn("thread", "new", OWNER)
            successor = store.live_input_queue("thread", "new", OWNER, producer=True)
            with pytest.raises(ConflictError):
                await successor.commit(None, {"head": b"early"}, notify=False)
            await peer.start_turn("thread", "new", OWNER)
            assert await successor.get_pending_input() == []
        elif change == "finish":
            await peer.finish_turn("thread", "run", TurnOutcome.COMPLETED, OWNER)
        else:
            status = LockedStatus() if change == "lock" else ClosedStatus()
            await peer.patch_thread("thread", {"status": status}, OWNER)
        with pytest.raises(ConflictError):
            await send.commit(head, {"head": b"late"}, notify=True)
        with pytest.raises(ConflictError):
            await send.read_fields(["head"])
        assert (await receive.read_fields(["head"]))["head"] == head
    recovered = await receive.inspect_recovery()
    assert not recovered.active and [item.id for item in recovered.pending] == ["one"]
    await receive.confirm_transfer(["one"])
    assert await receive.get_pending_input() == []


@pytest.mark.parametrize("version", [0, 1, 2, 3, 4])
async def test_schema_upgrade_preserves_existing_turns(tmp_path: Path, version: int):
    path = tmp_path / "upgrade.db"
    store = await start(path)
    before = await store.execution_status("thread", "run", OWNER)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE live_input_fields")
        conn.execute(f"PRAGMA user_version = {version}")
    upgraded = SQLiteThreadStore[RequestContext](path)
    assert await upgraded.execution_status("thread", "run", OWNER) == before
    assert await upgraded.load_turn_state("thread", "run", OWNER) is TurnState.RUNNING
    await upgraded.live_input_queue("thread", "run", OWNER, producer=True).add_input(
        "after"
    )
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (5,)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_failed_upgrade_leaves_schema_four_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "upgrade.db"
    SQLiteThreadStore(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE live_input_fields")
        conn.execute("PRAGMA user_version = 4")
    create = _sqlite_live_input.create_schema

    def fail(conn):
        create(conn)
        raise sqlite3.OperationalError("interrupted")

    monkeypatch.setattr(_sqlite_live_input, "create_schema", fail)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        SQLiteThreadStore(path)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
        assert not conn.execute("PRAGMA table_info(live_input_fields)").fetchall()


async def test_cancelled_patch_waits_for_sqlite_to_settle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "cancel.db"
    store = await start(path)
    queue = store.live_input_queue("thread", "run", OWNER, producer=True)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = Event()
    connect = store._create_connection

    def pause(sql):
        if "INSERT INTO live_input_fields" in sql:
            loop.call_soon_threadsafe(entered.set)
            release.wait(5)

    def traced():
        conn = connect()
        conn.set_trace_callback(pause)
        return conn

    monkeypatch.setattr(store, "_create_connection", traced)
    task = asyncio.create_task(queue.commit(None, {"head": b"first"}, notify=False))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    peer = SQLiteThreadStore[RequestContext](path).live_input_queue(
        "thread", "run", OWNER, producer=False
    )
    assert await peer.read_fields(["head"]) == {"head": b"first"}
