"""A proposed turn ID identifies the write to check, even after a lost reply."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore, seed_thread
from tests.helpers.storage_contract import make_thread, tool_invocation
from tests.test_approval_store import CHECKPOINT, DECISIONS, start_turn
from tests.test_native_history import OWNER, message
from turnspan._approval_inputs import ApprovalInputs
from turnspan.actions import IncomingAction
from turnspan.attachments import AttachmentFileStore, AttachmentService
from turnspan.diagnostics import Diagnostic, Operation, Outcome, RequestOutcome
from turnspan.errors import (
    ConflictError,
    FailureCode,
    InvalidOperationError,
    NotFoundError,
    Recovery,
)
from turnspan.models import ClientToolCallItem, FileAttachment, StructuredInputItem
from turnspan.operations import (
    ClientToolCallbackResult,
    CreateThread,
    DeleteAttachment,
    ReadThread,
    ResumeClientTool,
    RetryResponse,
    StreamWidgetAction,
    StructuredInputSubmission,
    SubmitForm,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TextReply, TurnState


@pytest.mark.parametrize("stage", ["begin_turn", "begin_retry"])
@pytest.mark.parametrize("fault", ["before", "after", "unreadable"])
async def test_admission_checks_only_the_proposed_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, fault: str
):
    path = tmp_path / "admit.db"
    store = SQLiteThreadStore[RequestContext](path)
    model = ScriptedModel([])
    reports: list[Diagnostic] = []
    server = Server(
        Agent(name="A", model=model),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
    )
    operation = CreateThread(input=message("private text"))
    if stage == "begin_retry":
        result = await server.execute(operation, OWNER)
        assert isinstance(result, StreamingResult) and result.thread_id
        await result.aclose()
        (item,) = (
            await store.load_thread_items(result.thread_id, None, 1, "asc", OWNER)
        ).data
        operation = RetryResponse(thread_id=result.thread_id, item_id=item.id)

    write = getattr(store, stage)
    timeout = TimeoutError("private write")

    async def lose_reply(*args, **kwargs):
        if fault != "before":
            await write(*args, **kwargs)
        raise timeout

    attempt = AsyncMock(side_effect=lose_reply)
    read = AsyncMock(wraps=store.load_turn_state)
    if fault == "unreadable":
        read.side_effect = OSError("private read")
    monkeypatch.setattr(store, stage, attempt)
    monkeypatch.setattr(store, "load_turn_state", read)
    with pytest.raises(TimeoutError) as exc:
        await server.execute(operation, OWNER)
    assert exc.value is timeout
    assert not model.calls
    attempt.assert_awaited_once()
    assert attempt.await_args is not None
    thread_id, turn_id, context = attempt.await_args.args
    read.assert_awaited_once_with(thread_id, turn_id, context)
    assert context is OWNER
    primary, *others = reports
    assert primary.operation is (
        Operation.THREAD_CREATE if stage == "begin_turn" else Operation.RESPONSE_RETRY
    )
    assert primary.stage == stage and primary.turn_id == turn_id
    assert primary.code is FailureCode.STORAGE
    assert primary.recovery is Recovery.VERIFY and not primary.retry_safe
    assert primary.state is (TurnState.ACCEPTED if fault == "after" else None)
    if fault == "unreadable":
        (secondary,) = others
        assert secondary.stage == "reconcile_turn"
        assert secondary.parent_failure_id == primary.failure_id
        assert secondary.turn_id == turn_id
    else:
        assert not others
    assert "private" not in repr(reports)
    reopened = SQLiteThreadStore[RequestContext](path)
    if fault == "before":
        with pytest.raises(NotFoundError):
            await reopened.load_turn_state(thread_id, turn_id, OWNER)
    else:
        assert (
            await reopened.load_turn_state(thread_id, turn_id, OWNER)
            is TurnState.ACCEPTED
        )


@pytest.mark.parametrize(
    "error",
    [NotFoundError, ConflictError, InvalidOperationError, asyncio.CancelledError],
)
async def test_expected_admission_exit_does_not_probe_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
):
    store = SQLiteThreadStore[RequestContext](tmp_path / "reject.db")
    read = AsyncMock()
    monkeypatch.setattr(store, "begin_turn", AsyncMock(side_effect=error))
    monkeypatch.setattr(store, "load_turn_state", read)
    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []
    server = Server(
        Agent(name="A"),
        store=store,
        on_diagnostic=reports.append,
        on_request_finished=outcomes.append,
    )
    with pytest.raises(error):
        await server.execute(CreateThread(input=message("test")), OWNER)
    read.assert_not_awaited()
    assert not reports
    (outcome,) = outcomes
    assert outcome.state is None and outcome.failure_id is None
    assert outcome.outcome is (
        Outcome.CANCELLED if error is asyncio.CancelledError else Outcome.REJECTED
    )


@pytest.mark.parametrize(
    ("method", "stage", "code"),
    [
        ("begin_attachment_deletion", "claim_deletion", "attachment.claim_failed"),
        ("delete_attachment", "delete_file", "attachment.delete_file_failed"),
        (
            "finish_attachment_deletion",
            "finalize_deletion",
            "attachment.finalize_failed",
        ),
    ],
)
async def test_deletion_identifies_the_unconfirmed_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, stage: str, code: str
):
    store = SQLiteStore(tmp_path / "deletion.db")
    files = AsyncMock(spec=AttachmentFileStore)
    await store.save_attachment(
        FileAttachment(id="file", name="private.txt", mime_type="text/plain"), OWNER
    )
    target = files if method == "delete_attachment" else store
    monkeypatch.setattr(
        target, method, AsyncMock(side_effect=TimeoutError("private detail"))
    )
    reports: list[Diagnostic] = []
    server = Server(
        Agent(name="A"),
        store=store,
        attachments=AttachmentService(files=files),
        on_diagnostic=reports.append,
    )
    with pytest.raises(TimeoutError):
        await server.execute(DeleteAttachment(attachment_id="file"), OWNER)
    (report,) = reports
    assert report.operation is Operation.ATTACHMENT_DELETE
    assert report.stage == stage and report.code == code
    assert report.recovery is Recovery.VERIFY and not report.retry_safe
    assert "private" not in repr(report)
    assert files.delete_attachment.await_count == int(stage != "claim_deletion")


@pytest.mark.parametrize("stage", ["load_thread", "load_thread_items"])
async def test_read_identifies_metadata_or_item_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
):
    store = SQLiteThreadStore[RequestContext](tmp_path / "read.db")
    thread = make_thread()
    await seed_thread(store, thread, OWNER)
    monkeypatch.setattr(store, stage, AsyncMock(side_effect=TimeoutError()))
    reports: list[Diagnostic] = []
    server = Server(Agent(name="A"), store=store, on_diagnostic=reports.append)
    with pytest.raises(TimeoutError):
        await server.execute(ReadThread(thread_id=thread.id), OWNER)
    (report,) = reports
    assert report.operation is Operation.THREAD_READ
    assert report.stage == stage and report.code is FailureCode.STORAGE


@pytest.mark.parametrize(
    "stage", ["claim_approval", "claim_client_tool", "claim_pending_item"]
)
async def test_receipt_replay_reports_actual_successor_after_lost_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
):
    path = tmp_path / "receipt.db"
    store = SQLiteThreadStore[RequestContext](path)
    thread = await start_turn(store, OWNER)
    if stage == "claim_approval":
        policy = ApprovalInputs.capture(Agent(name="A"), None)
        bound = CHECKPOINT.model_copy(
            update={"input_binding": policy.binding(CHECKPOINT)}
        )
        await store.pause_for_approval(thread.id, "original", bound, OWNER)
    elif stage == "claim_client_tool":
        call = ClientToolCallItem(
            id="input",
            thread_id=thread.id,
            created_at=thread.created_at,
            name="choose",
            arguments={},
        )
        await store.register_client_tool_call(
            thread.id, call, tool_invocation(call, "original"), OWNER
        )
    else:
        form = StructuredInputItem(
            id="input", thread_id=thread.id, created_at=thread.created_at, inputs=[]
        )
        await store.add_thread_item(thread.id, form, OWNER, turn_id="original")

    reports: list[Diagnostic] = []
    outcomes: list[RequestOutcome] = []

    async def submit(db: SQLiteThreadStore[RequestContext]):
        server = Server(
            Agent(name="A", model=ScriptedModel([])),
            store=db,
            on_diagnostic=reports.append,
            on_request_finished=outcomes.append,
        )
        if stage == "claim_approval":
            return (
                await server.approve(thread.id, "original", DECISIONS, OWNER)
            ).turn_id
        if stage == "claim_client_tool":
            operation = ResumeClientTool(
                thread_id=thread.id,
                result=ClientToolCallbackResult(item_id="input", output="private"),
            )
        else:
            operation = SubmitForm(
                thread_id=thread.id, item_id="input", input=StructuredInputSubmission()
            )
        stream = await server.execute(operation, OWNER)
        assert isinstance(stream, StreamingResult)
        await stream.aclose()
        return stream.turn_id

    claim = getattr(store, stage)

    async def lose_reply(*args, **kwargs):
        await claim(*args, **kwargs)
        raise TimeoutError("private reply")

    monkeypatch.setattr(store, stage, lose_reply)
    with pytest.raises(TimeoutError):
        await submit(store)
    (report,) = reports
    assert report.stage == stage
    assert report.turn_id and report.state is TurnState.ACCEPTED
    # Replay after a restart must use the original successor.
    assert await submit(SQLiteThreadStore(path)) == report.turn_id
    failed, replay = outcomes
    assert failed.failure_id == report.failure_id and not replay.failure_id
    assert replay.turn_id == failed.turn_id == report.turn_id
    assert replay.state is TurnState.ACCEPTED

    # A lost reply to an identical replay is ambiguous. The proposed ID
    # does not exist and must not inherit another attempt's state.
    with pytest.raises(TimeoutError):
        await submit(store)
    assert reports[-1].turn_id != report.turn_id
    assert reports[-1].state is None
    assert "private" not in repr(reports) + repr(outcomes)


async def test_nested_turn_cannot_replace_outer_outcome_id(tmp_path: Path):
    store = SQLiteThreadStore[RequestContext](tmp_path / "nested.db")
    thread = make_thread()
    await seed_thread(store, thread, OWNER)
    outcomes: list[RequestOutcome] = []

    async def action(turn):
        nested = await server.execute(
            CreateThread(input=message("nested")), turn.context
        )
        assert isinstance(nested, StreamingResult) and nested.turn_id != turn.id
        await nested.aclose()
        assert nested.final_state is TurnState.ABANDONED
        yield TextReply("Done.")

    server = Server(
        Agent(name="A", model=ScriptedModel([])),
        store=store,
        stream_actions={"choose": action},
        on_request_finished=outcomes.append,
    )
    stream = await server.execute(
        StreamWidgetAction(thread_id=thread.id, action=IncomingAction(type="choose")),
        OWNER,
    )
    assert isinstance(stream, StreamingResult)
    assert [event async for event in stream]
    (outcome,) = outcomes
    assert outcome.operation is Operation.ACTION_STREAM
    assert outcome.request_id == stream.request_id
    assert outcome.state is stream.final_state is TurnState.COMPLETED
    assert outcome.turn_id == stream.turn_id
