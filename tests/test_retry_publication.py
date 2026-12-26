"""A replacement belongs to the active retry until it can be published."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, RunConfig
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_approval_handoffs import record
from tests.test_callback_history import Mode, reader, worker
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.errors import ConflictError, NotFoundError
from turnspan.execution import WaitReason
from turnspan.models import StructuredInputItem, UserMessageItem
from turnspan.operations import (
    AddUserMessage,
    ClientToolCallbackResult,
    CreateThread,
    ResumeClientTool,
    RetryResponse,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState

type Delivery = Literal["streaming", "reviewed_text"]


def reopen(path: Path, model: ScriptedModel, delivery: Delivery = "streaming"):
    return Server(
        Agent(
            name="Retry", model=model, tools=[record], output_guardrails=[allow_text]
        ),
        store=SQLiteThreadStore[RequestContext](path),
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )


async def seed(path: Path) -> RetryResponse:
    model = ScriptedModel([
        ModelStep(output=[assistant_message("Original")], response_id="resp_first"),
        ModelStep(output=[assistant_message("Later answer")], response_id="resp_later"),
    ])
    server = reopen(path, model)
    initial = await server.execute(CreateThread(input=message("First")), OWNER)
    assert isinstance(initial, StreamingResult) and initial.thread_id
    events = await run(initial)
    anchor = next(
        event.item.id
        for event in events
        if event.type == "thread.item.done" and isinstance(event.item, UserMessageItem)
    )
    later = await server.execute(
        AddUserMessage(thread_id=initial.thread_id, input=message("Later")), OWNER
    )
    assert isinstance(later, StreamingResult)
    await run(later)
    return RetryResponse(thread_id=initial.thread_id, item_id=anchor)


async def transcript(path: Path, retry: RetryResponse):
    reopened = SQLiteThreadStore[RequestContext](path)
    return (
        await reopened.load_thread_items(
            retry.thread_id, None, 100, "asc", OWNER, include_hidden=False
        )
    ).data


def history(path: Path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT items, response_id FROM model_exchanges WHERE committed = 1 ORDER BY sequence"
        ).fetchall()


def assert_settled(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM retry_candidates").fetchone() == (0,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    "end", ["abandoned", "cancelled", "failed", "replaced", "published", "rollback"]
)
async def test_retry_switches_both_histories_only_on_success(
    tmp_path: Path, delivery: Delivery, end: str
):
    path = tmp_path / "retry.db"
    retry = await seed(path)
    before, exchanges = await transcript(path, retry), history(path)
    assert len(before) == 4 and len(exchanges) == 2
    model = ScriptedModel([
        ModelStep(error=TimeoutError("synthetic"))
        if end == "failed"
        else [assistant_message("Replacement")]
    ])
    server = reopen(path, model, delivery)
    stream = await server.execute(retry, OWNER)
    assert isinstance(stream, StreamingResult)
    assert await transcript(path, retry) == before and history(path) == exchanges
    if end in ("abandoned", "cancelled"):
        if end == "cancelled":
            await anext(stream)
        await stream.aclose()
        assert stream.final_state is (
            TurnState.CANCELLED if end == "cancelled" else TurnState.ABANDONED
        )
    elif end == "replaced":
        winner = await reopen(path, model).execute(retry, OWNER)
        assert isinstance(winner, StreamingResult)
        await stream.aclose()
        assert stream.final_state is TurnState.SUPERSEDED
        await winner.aclose()
    else:
        if end == "rollback":
            with closing(sqlite3.connect(path)) as db:
                db.execute("""CREATE TRIGGER reject_publish BEFORE DELETE ON items
                     WHEN OLD.position = 2 BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
        await run(
            stream, TurnState.COMPLETED if end == "published" else TurnState.FAILED
        )
        assert "Original" not in str(model.calls[0].input)
        assert "Later" not in str(model.calls[0].input)
    after = await transcript(path, retry)
    assert_settled(path)
    if end == "published":
        assert len(after) == 2 and after[0] == before[0] and "Replacement" in str(after)
        assert len(history(path)) == 1 and "Replacement" in str(history(path))
    else:
        assert after == before and history(path) == exchanges


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("success", [True, False])
async def test_retry_survives_approval_restart(
    tmp_path: Path, delivery: Delivery, success: bool
):
    path = tmp_path / "approval.db"
    retry = await seed(path)
    before, exchanges = await transcript(path, retry), history(path)
    model = ScriptedModel([
        [function_call("record", {}, call_id="review")],
        [assistant_message("Updated")] if success else ModelStep(error=TimeoutError()),
    ])
    paused = await reopen(path, model, delivery).execute(retry, OWNER)
    assert isinstance(paused, StreamingResult) and paused.turn_id
    await run(paused, TurnState.WAITING)
    peer = reopen(path, model, delivery)
    t = retry.thread_id
    (review,) = await peer.pending_reviews(
        t, paused.turn_id, OWNER, summarize=lambda _: "Allow"
    )
    receipt = await peer.approve(t, paused.turn_id, {review: True}, OWNER)
    assert await transcript(path, retry) == before and history(path) == exchanges
    resumed = await reopen(path, model, delivery).continue_approval(
        t, receipt.turn_id, OWNER
    )
    await run(resumed, TurnState.COMPLETED if success else TurnState.FAILED)
    assert_settled(path)
    if success:
        assert "Updated" in str(
            await transcript(path, retry)
        ) and "Original" not in str(history(path))
    else:
        assert await transcript(path, retry) == before and history(path) == exchanges


@pytest.mark.parametrize("memory", ["local", "responses"])
@pytest.mark.parametrize("callback", ["local", "responses"])
@pytest.mark.parametrize("success", [True, False])
async def test_retry_survives_browser_restart(
    tmp_path: Path, memory: Mode, callback: Mode, success: bool
):
    path = tmp_path / "callback.db"
    retry = await seed(path)
    before, exchanges = await transcript(path, retry), history(path)
    model = ScriptedModel([
        ModelStep(
            output=[function_call("read", {}, call_id="read")], response_id="resp_call"
        ),
        [assistant_message("Updated")] if success else ModelStep(error=TimeoutError()),
    ])
    paused = await worker(path, reader(model), memory, callback).execute(retry, OWNER)
    assert isinstance(paused, StreamingResult)
    await run(paused, TurnState.WAITING)
    assert model.calls[0].previous_response_id is None
    pending = await transcript(path, retry)
    assert pending[:-1] == before and pending[-1].type == "client_tool_call"
    assert history(path) == exchanges
    operation = ResumeClientTool(
        thread_id=retry.thread_id,
        result=ClientToolCallbackResult(item_id=pending[-1].id, output="reading"),
    )
    resumed = await worker(path, reader(model), memory, callback).execute(
        operation, OWNER
    )
    assert isinstance(resumed, StreamingResult)
    assert await transcript(path, retry) == before
    await run(resumed, TurnState.COMPLETED if success else TurnState.FAILED)
    assert model.calls[1].previous_response_id == (
        "resp_call" if callback == "responses" else None
    )
    assert "Original" not in json.dumps(model.calls[1].input)
    assert_settled(path)
    if success:
        assert "Updated" in str(
            await transcript(path, retry)
        ) and "Original" not in str(history(path))
    else:
        assert await transcript(path, retry) == before and history(path) == exchanges


async def test_provisional_items_are_isolated_and_discarded_when_superseded(
    tmp_path: Path,
):
    path = tmp_path / "store.db"
    retry = await seed(path)
    t = retry.thread_id
    before, exchanges = await transcript(path, retry), history(path)
    store = SQLiteThreadStore[RequestContext](path)
    target = await store.load_retry_target(t, retry.item_id, OWNER)
    await store.begin_retry(t, "retry", OWNER, target=target)
    await store.start_turn(t, "retry", OWNER)
    extra = before[1].model_copy(update={"id": "provisional"})
    await store.add_thread_item(t, extra, OWNER, turn_id="retry")
    assert await transcript(path, retry) == before
    with pytest.raises(NotFoundError):
        await store.load_item(t, extra.id, OWNER)
    with pytest.raises(ConflictError):
        await store.delete_thread_item(t, before[-1].id, OWNER, turn_id="retry")
    with pytest.raises(ConflictError):
        await store.save_item(t, before[1], OWNER)
    with pytest.raises(ConflictError):
        await store.add_thread_item(
            t, extra.model_copy(update={"id": "unowned"}), OWNER
        )
    await SQLiteThreadStore[RequestContext](path).begin_turn(t, "other", OWNER)
    assert (
        await store.finish_turn(t, "retry", TurnOutcome.COMPLETED, OWNER)
        is TurnState.SUPERSEDED
    )
    assert_settled(path)
    assert await transcript(path, retry) == before and history(path) == exchanges


@pytest.mark.parametrize("retrying", [False, True])
@pytest.mark.parametrize("action", ["cancel", "delete"])
async def test_remove_last_callback_retires_wait(
    tmp_path: Path, retrying: bool, action: str
):
    path = tmp_path / "callback.db"
    retry = await seed(path)
    thread = retry.thread_id
    before, exchanges = await transcript(path, retry), history(path)
    operation = (
        retry if retrying else AddUserMessage(thread_id=thread, input=message("Read"))
    )
    model = ScriptedModel([[function_call("read", {}, call_id="read")]])
    stream = await worker(path, reader(model)).execute(operation, OWNER)
    assert isinstance(stream, StreamingResult) and stream.turn_id
    await run(stream, TurnState.WAITING)
    callback = (await transcript(path, retry))[-1]
    assert callback.type == "client_tool_call"
    store = SQLiteThreadStore[RequestContext](path)
    await store.cancel_client_tool_call(thread, "unrelated", OWNER)
    if retrying and action == "delete":
        with pytest.raises(ConflictError):
            await store.delete_thread_items(thread, (callback.id, before[-1].id), OWNER)
    assert (
        await store.execution_status(thread, stream.turn_id, OWNER)
    ).wait is WaitReason.CLIENT_TOOL
    remove = (
        store.cancel_client_tool_call
        if action == "cancel"
        else store.delete_thread_item
    )
    await remove(thread, callback.id, OWNER)
    await remove(thread, callback.id, OWNER)
    status = await store.execution_status(thread, stream.turn_id, OWNER)
    assert status.state is TurnState.CANCELLED and status.wait is None
    assert (
        await store.load_client_tool_status(thread, callback.id, OWNER) == "cancelled"
    )
    assert_settled(path)
    assert history(path) == exchanges
    if retrying:
        assert await transcript(path, retry) == before
    with pytest.raises(ConflictError):
        await store.claim_client_tool(
            thread, callback.id, "late", OWNER, next_turn_id="late"
        )


@pytest.mark.parametrize("retrying", [False, True])
@pytest.mark.parametrize("action", ["delete", "claim"])
async def test_remove_last_form_retires_wait(
    tmp_path: Path, retrying: bool, action: str
):
    path = tmp_path / "forms.db"
    retry = await seed(path)
    thread = retry.thread_id
    before, exchanges = await transcript(path, retry), history(path)
    store = SQLiteThreadStore[RequestContext](path)
    if retrying:
        target = await store.load_retry_target(thread, retry.item_id, OWNER)
        await store.begin_retry(thread, "asking", OWNER, target=target)
    else:
        await store.begin_turn(thread, "asking", OWNER)
    await store.start_turn(thread, "asking", OWNER)
    form = StructuredInputItem(
        id="form", thread_id=thread, created_at=before[0].created_at, inputs=[]
    )
    for item in [form, form.model_copy(update={"id": "second"})]:
        await store.add_thread_item(thread, item, OWNER, turn_id="asking")
    assert (
        await store.finish_turn(thread, "asking", TurnOutcome.COMPLETED, OWNER)
        is TurnState.WAITING
    )
    peer = SQLiteThreadStore[RequestContext](path)
    await peer.delete_thread_item(thread, "second", OWNER)
    assert (
        await peer.execution_status(thread, "asking", OWNER)
    ).wait is WaitReason.FORM
    if action == "claim":
        answered = form.model_copy(update={"status": "answered"})
        await peer.claim_pending_item(thread, form, answered, OWNER)
        assert (
            await store.load_turn_state(thread, "asking", OWNER) is TurnState.COMPLETED
        )
        assert await store.load_item(thread, form.id, OWNER) == answered
    else:
        await peer.delete_thread_item(thread, form.id, OWNER)
        assert (
            await store.load_turn_state(thread, "asking", OWNER) is TurnState.CANCELLED
        )
        assert await transcript(path, retry) == before and history(path) == exchanges
    assert_settled(path)


async def test_wait_requires_pending_input(tmp_path: Path):
    path = tmp_path / "input.db"
    retry = await seed(path)
    t = retry.thread_id
    store = SQLiteThreadStore[RequestContext](path)
    await store.begin_turn(t, "ordinary", OWNER)
    await store.start_turn(t, "ordinary", OWNER)
    with pytest.raises(ConflictError):
        await store.finish_turn(t, "ordinary", TurnOutcome.WAITING, OWNER)
    assert (
        await store.finish_turn(t, "ordinary", TurnOutcome.CANCELLED, OWNER)
        is TurnState.CANCELLED
    )


@pytest.mark.parametrize("write", ["insert", "upsert", "replace_form"])
async def test_unscoped_writes_cannot_leave_an_empty_wait(tmp_path: Path, write: str):
    path = tmp_path / "edit.db"
    retry = await seed(path)
    thread = retry.thread_id
    store = SQLiteThreadStore[RequestContext](path)
    first = await store.load_item(thread, retry.item_id, OWNER)
    if write == "replace_form":
        owner = "ask"
        form = StructuredInputItem(
            id="form", thread_id=thread, created_at=first.created_at, inputs=[]
        )
        await store.begin_turn(thread, owner, OWNER)
        await store.start_turn(thread, owner, OWNER)
        await store.add_thread_item(thread, form, OWNER, turn_id=owner)
        await store.finish_turn(thread, owner, TurnOutcome.WAITING, OWNER)
        await store.save_item(
            thread, form.model_copy(update={"status": "skipped"}), OWNER
        )
    else:
        model = ScriptedModel([[function_call("read", {}, call_id="read")]])
        stream = await worker(path, reader(model)).execute(
            AddUserMessage(thread_id=thread, input=message("Read")), OWNER
        )
        assert isinstance(stream, StreamingResult) and stream.turn_id
        owner = stream.turn_id
        await run(stream, TurnState.WAITING)
        insert = store.add_thread_item if write == "insert" else store.save_item
        await insert(thread, first.model_copy(update={"id": "other"}), OWNER)
    assert await store.load_turn_state(thread, owner, OWNER) is TurnState.CANCELLED
