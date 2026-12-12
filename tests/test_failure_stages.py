"""A timeout should identify the operation that failed without exposing its input."""

from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from agents import Agent, RunConfig
from agents.testing import ModelStep, ScriptedModel

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.agent_input import InputConverter
from turnspan.attachments import AttachmentFileStore, AttachmentService
from turnspan.diagnostics import Diagnostic
from turnspan.errors import FailureCode, Recovery
from turnspan.models import FileAttachment
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    "stage",
    ["prepare_user_message", "convert_input", "load_model_history", "run_agent"],
)
async def test_distinguish_timeouts(
    tmp_path: Path,
    stage: str,
    delivery: Literal["streaming", "reviewed_text"],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    async def timeout(*args, **kwargs):
        raise TimeoutError("private detail")

    store = SQLiteThreadStore[RequestContext](tmp_path / "history.db")
    if stage == "load_model_history":
        monkeypatch.setattr(store, "load_model_history", timeout)
    converter = InputConverter()
    if stage == "convert_input":
        monkeypatch.setattr(converter, "convert", timeout)
    model = ScriptedModel([ModelStep(responder=timeout)])
    reports: list[Diagnostic] = []
    server = Server(
        on_diagnostic=reports.append,
        agent=Agent(name="Agent", model=model, output_guardrails=[allow_text]),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
        delivery=delivery,
        input_converter=lambda _: converter,
        prepare_user_message=timeout if stage == "prepare_user_message" else None,
    )
    request = CreateThread(input=message("private input"))
    if stage == "prepare_user_message":
        with pytest.raises(TimeoutError):
            await server.execute(request, OWNER)
        turn_id = None
    else:
        stream = await server.execute(request, OWNER)
        assert isinstance(stream, StreamingResult)
        events = await run(stream, TurnState.FAILED)
        assert "private detail" not in str(events)
        turn_id = stream.turn_id

    (record,) = [r for r in caplog.records if r.name == "turnspan"]
    assert vars(record)["turnspan_operation"] == stage
    assert vars(record)["turnspan_turn_id"] == turn_id
    assert vars(record)["turnspan_error_type"] == "TimeoutError"
    assert not record.exc_info and "private" not in caplog.text
    (report,) = reports
    assert report.operation == stage and report.turn_id == turn_id
    assert (
        report.request_id and report.request_id == vars(record)["turnspan_request_id"]
    )
    assert report.recovery is Recovery.VERIFY
    assert report.elapsed_ms is not None and report.elapsed_ms >= 0
    assert report.code is vars(record)["turnspan_code"]
    assert (
        report.code
        is {
            "prepare_user_message": FailureCode.PREPARATION,
            "convert_input": FailureCode.INPUT,
            "load_model_history": FailureCode.HISTORY,
            "run_agent": FailureCode.AGENT,
        }[stage]
    )
    assert "private" not in repr(report)
    assert bool(model.calls) == (stage == "run_agent")


async def test_direct_file_verification_reports_stage(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    files = AsyncMock(spec=AttachmentFileStore)
    files.verify_upload.side_effect = TimeoutError("private upload")
    server = Server(
        Agent(name="Files", model=ScriptedModel([])),
        store=SQLiteThreadStore[RequestContext](tmp_path / "upload.db"),
        attachments=AttachmentService(files=files),
        run_config=RunConfig(tracing_disabled=True),
    )
    upload = FileAttachment(id="file", name="private.txt", mime_type="text/plain")
    with pytest.raises(TimeoutError):
        await server.register_uploaded_attachment(upload, OWNER)
    (record,) = [r for r in caplog.records if r.name == "turnspan"]
    assert vars(record)["turnspan_operation"] == "verify_upload"
    assert vars(record)["turnspan_turn_id"] is None
    assert "private" not in caplog.text
