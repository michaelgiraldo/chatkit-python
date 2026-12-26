"""Storage failures cannot authorize browser messages or retries."""

from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel

from tests._types import RequestContext
from tests.helpers.mock_store import seed_thread
from tests.helpers.server import DEFAULT_CONTEXT, decode_event
from tests.helpers.storage_contract import make_thread
from tests.helpers.turn_server import create_thread
from tests.test_fastapi import make_client
from tests.test_native_history import allow_text
from turnspan.actions import IncomingAction
from turnspan.diagnostics import Diagnostic
from turnspan.errors import (
    CustomStreamError,
    ErrorCode,
    FailureCode,
    Recovery,
    StreamError,
)
from turnspan.events import ErrorEvent
from turnspan.models import UserMessageItem
from turnspan.operations import ListThreads, StreamWidgetAction
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ThreadPatch
from turnspan.turns import RunAgent, TextReply, TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("stage", ["begin_turn", "load_model_history"])
@pytest.mark.parametrize("custom", [True, False], ids=["custom", "coded"])
async def test_store_cannot_request_retry(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    stage: str,
    custom: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    path = tmp_path / "turn.db"
    store = SQLiteThreadStore[RequestContext](path)
    begin_turn = store.begin_turn

    async def fail(*args, **kwargs):
        if stage == "begin_turn":
            # Losing the acknowledgement does not undo the saved message.
            await begin_turn(*args, **kwargs)
        if custom:
            raise CustomStreamError("private storage detail", allow_retry=True)
        raise StreamError(ErrorCode.STREAM_ERROR, allow_retry=True)

    monkeypatch.setattr(store, stage, fail)
    reports: list[Diagnostic] = []
    model = ScriptedModel([])
    server = Server(
        Agent(name="Test", model=model, output_guardrails=[allow_text]),
        store=store,
        on_diagnostic=reports.append,
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )
    with make_client(server) as client:
        response = client.post("/chatkit", json=create_thread().model_dump(mode="json"))
    request_id = response.headers["x-request-id"]
    if stage == "begin_turn":
        assert response.status_code == 500
        assert request_id in response.json()["detail"]
        assert "allow_retry" not in response.text
    else:
        assert response.status_code == 200
        events = [decode_event(line) for line in response.content.splitlines() if line]
        (error,) = [e for e in events if isinstance(e, ErrorEvent)]
        assert not error.allow_retry
        assert error.message and request_id in error.message

    (report,) = reports
    assert report.stage == stage and report.request_id == request_id
    assert report.code is (
        FailureCode.STORAGE if stage == "begin_turn" else FailureCode.HISTORY
    )
    assert report.recovery is Recovery.VERIFY
    assert "private storage detail" not in response.text + caplog.text + repr(report)
    assert not model.calls

    reopened = SQLiteThreadStore[RequestContext](path)
    (thread,) = (await reopened.load_threads(2, None, "asc", DEFAULT_CONTEXT)).data
    page = await reopened.load_thread_items(thread.id, None, 2, "asc", DEFAULT_CONTEXT)
    (item,) = page.data
    assert isinstance(item, UserMessageItem)


async def test_app_can_offer_retry_before_accepting_a_message(tmp_path: Path):
    async def reject(*args):
        raise CustomStreamError("Please try again.", allow_retry=True)

    store = SQLiteThreadStore[RequestContext](tmp_path / "app.db")
    server = Server(
        Agent(name="Test", model=ScriptedModel([])),
        store=store,
        prepare_user_message=reject,
        run_config=RunConfig(tracing_disabled=True),
    )
    with make_client(server) as client:
        response = client.post("/chatkit", json=create_thread().model_dump(mode="json"))
    assert response.status_code == 200
    assert decode_event(response.content) == ErrorEvent(
        message="Please try again.", allow_retry=True
    )
    assert not (await store.load_threads(1, None, "asc", DEFAULT_CONTEXT)).data


@pytest.mark.parametrize(
    ("stage", "code"),
    [
        ("action", None),
        ("patch_thread", FailureCode.STORAGE),
        ("load_threads", FailureCode.STORAGE),
        ("generate_item_id", FailureCode.STORAGE),
        ("load_model_history", FailureCode.HISTORY),
    ],
)
async def test_action_cannot_make_nested_store_errors_public(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    code: FailureCode | None,
):
    store = SQLiteThreadStore[RequestContext](tmp_path / "action.db")
    thread = make_thread()
    await seed_thread(store, thread, DEFAULT_CONTEXT)

    def fail(*args, **kwargs):
        raise CustomStreamError("private storage detail", allow_retry=True)

    if stage != "action":
        monkeypatch.setattr(store, stage, fail)

    async def action(turn):
        if stage == "action":
            raise CustomStreamError("Pick another option.", allow_retry=True)
        if stage == "load_threads":
            await server.execute(ListThreads(), turn.context)
        elif stage == "generate_item_id":
            yield TextReply("Here is a reply.")
        elif stage == "patch_thread":
            yield await server.update_thread(turn, ThreadPatch(title="Updated"))

    async def summarize(turn):
        return RunAgent("Summarize the conversation.")

    reports: list[Diagnostic] = []
    model = ScriptedModel([])
    server = Server(
        Agent(name="Test", model=model),
        store=store,
        stream_actions={
            "choose": summarize if stage == "load_model_history" else action
        },
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(
        StreamWidgetAction(thread_id=thread.id, action=IncomingAction(type="choose")),
        DEFAULT_CONTEXT,
    )
    assert isinstance(stream, StreamingResult)
    (error,) = [event async for event in stream if isinstance(event, ErrorEvent)]
    assert stream.final_state is TurnState.FAILED
    assert not model.calls
    if code is None:
        assert error == ErrorEvent(message="Pick another option.", allow_retry=True)
        assert not reports
    else:
        (report,) = reports
        expected = "generate_id" if stage == "generate_item_id" else stage
        assert report.stage == expected and report.code is code
        assert report.recovery is Recovery.VERIFY
        assert report.request_id == stream.request_id
        assert not error.allow_retry
        assert error.message and stream.request_id in error.message
        assert "private storage detail" not in error.message + repr(report)
