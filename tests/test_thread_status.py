"""Thread status is an admission rule, even with stale clients or two workers."""

from pathlib import Path

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_approval_handoffs import pause, record
from tests.test_native_history import OWNER, message, run
from turnspan import Server
from turnspan.actions import IncomingAction
from turnspan.errors import ConflictError, NotFoundError
from turnspan.models import ActiveStatus, ClosedStatus, LockedStatus
from turnspan.operations import (
    AddUserMessage,
    CreateThread,
    DeleteThread,
    ReadThread,
    RenameThread,
    RetryResponse,
    RunWidgetAction,
    StreamWidgetAction,
)
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ThreadPatch
from turnspan.turns import TurnState


@pytest.mark.parametrize("status", [LockedStatus(), ClosedStatus()])
@pytest.mark.parametrize(
    "operation", ["message", "retry", "rename", "delete", "sync", "stream"]
)
async def test_inactive_thread_is_readable_but_accepts_no_browser_writes(
    tmp_path: Path, status, operation
):
    db = tmp_path / "threads.db"
    store = SQLiteThreadStore[RequestContext](db)
    peer = SQLiteThreadStore[RequestContext](db)
    model = ScriptedModel([[assistant_message("first answer")]])
    calls = []

    async def prepare(thread, item, context):
        calls.append("prepare")
        return item

    async def sync(thread, action, sender, context):
        calls.append("sync")

    async def stream(turn):
        calls.append("stream")
        yield await server.update_thread(turn, ThreadPatch(title="updated"))

    server = Server(
        Agent(name="Test", model=model),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
        prepare_user_message=prepare,
        sync_actions={"test": sync},
        stream_actions={"test": stream},
    )
    first = await server.execute(CreateThread(input=message("first")), OWNER)
    assert isinstance(first, StreamingResult) and first.thread_id
    await run(first)
    tid = first.thread_id
    page = await store.load_thread_items(tid, None, 10, "asc", OWNER)
    question = next(i for i in page.data if i.type == "user_message")
    await peer.patch_thread(tid, {"status": status}, OWNER)
    before = await server.execute(ReadThread(thread_id=tid), OWNER)
    action = IncomingAction(type="test")
    command = {
        "message": AddUserMessage(thread_id=tid, input=message("second")),
        "retry": RetryResponse(thread_id=tid, item_id=question.id),
        "rename": RenameThread(thread_id=tid, title="unexpected"),
        "delete": DeleteThread(thread_id=tid),
        "sync": RunWidgetAction(thread_id=tid, action=action),
        "stream": StreamWidgetAction(thread_id=tid, action=action),
    }[operation]
    with pytest.raises(ConflictError):
        await server.execute(command, OWNER)
    assert calls == ["prepare"]
    assert len(model.calls) == 1
    assert await server.execute(ReadThread(thread_id=tid), OWNER) == before
    with pytest.raises(NotFoundError):
        await server.execute(command, RequestContext(user_id="other"))


async def test_lock_between_preparation_and_acceptance_cannot_supersede_turn(
    tmp_path: Path,
):
    db = tmp_path / "race.db"
    store = SQLiteThreadStore[RequestContext](db)
    peer = SQLiteThreadStore[RequestContext](db)

    async def prepare(thread, item, context):
        if item.content[0].text == "second":
            await peer.patch_thread(thread.id, {"status": LockedStatus()}, context)
        return item

    server = Server(
        Agent(name="Test", model=ScriptedModel([])),
        store=store,
        prepare_user_message=prepare,
    )
    first = await server.execute(CreateThread(input=message("first")), OWNER)
    assert isinstance(first, StreamingResult) and first.thread_id and first.turn_id
    try:
        with pytest.raises(ConflictError):
            await server.execute(
                AddUserMessage(thread_id=first.thread_id, input=message("second")),
                OWNER,
            )
        assert (
            await store.load_turn_state(first.thread_id, first.turn_id, OWNER)
            == TurnState.ACCEPTED
        )
        page = await store.load_thread_items(first.thread_id, None, 10, "asc", OWNER)
        assert len(page.data) == 1
    finally:
        await first.aclose()


async def test_lock_blocks_approval_claim_and_start_without_burning_receipt(
    tmp_path: Path,
):
    db = tmp_path / "reviews.db"
    store = SQLiteThreadStore[RequestContext](db)
    peer = SQLiteThreadStore[RequestContext](db)
    model = ScriptedModel([
        [function_call("record", {}, call_id="one")],
        [assistant_message("finished")],
    ])
    server = Server(
        Agent(name="Test", model=model, tools=[record]),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
    )
    thread, parent = await pause(server)
    (review,) = await server.pending_reviews(
        thread, parent, OWNER, summarize=lambda _: "Review"
    )
    decisions = {review: True}
    await peer.patch_thread(thread, {"status": LockedStatus()}, OWNER)
    with pytest.raises(ConflictError):
        await server.approve(thread, parent, decisions, OWNER)
    assert await store.load_turn_state(thread, parent, OWNER) == TurnState.WAITING
    await peer.patch_thread(thread, {"status": ActiveStatus()}, OWNER)
    receipt = await server.approve(thread, parent, decisions, OWNER)
    accepted = await server.continue_approval(thread, receipt.turn_id, OWNER)
    await peer.patch_thread(thread, {"status": ClosedStatus()}, OWNER)
    assert await server.approve(thread, parent, decisions, OWNER) == receipt
    assert [event.type async for event in accepted] == ["error"]
    assert (
        await store.load_turn_state(thread, receipt.turn_id, OWNER)
        == TurnState.ACCEPTED
    )
    assert len(model.calls) == 1
    await peer.patch_thread(thread, {"status": ActiveStatus()}, OWNER)
    await run(await server.continue_approval(thread, receipt.turn_id, OWNER))
    assert len(model.calls) == 2


async def test_lock_before_first_read_abandons_unstarted_message(tmp_path: Path):
    store = SQLiteThreadStore[RequestContext](tmp_path / "delayed.db")
    model = ScriptedModel([[assistant_message("not sent")]])
    server = Server(
        Agent(name="Test", model=model),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("text")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    await store.patch_thread(stream.thread_id, {"status": LockedStatus()}, OWNER)
    assert [event.type async for event in stream] == ["error"]
    assert not model.calls
    assert stream.final_state == TurnState.ABANDONED
    assert (
        await store.load_turn_state(stream.thread_id, stream.turn_id, OWNER)
        == TurnState.ABANDONED
    )
