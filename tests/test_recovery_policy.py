"""An agent may have performed an external action before delivery fails."""

import sqlite3
from contextlib import closing

import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunConfig,
    function_tool,
    output_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from tests.test_native_history import OWNER, message
from turnspan import Server
from turnspan.diagnostics import Diagnostic
from turnspan.errors import (
    CustomStreamError,
    ErrorCode,
    FailureCode,
    Recovery,
    StreamError,
)
from turnspan.events import ErrorEvent
from turnspan.operations import CreateThread
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("fault", ["before", "after", "unreadable", "guardrail"])
async def test_recovery_uses_persisted_outcome_not_exception(tmp_path, fault):
    path = tmp_path / "writes.db"
    effects = []

    @function_tool
    async def record() -> str:
        """Record a synthetic effect."""
        effects.append(1)
        return "done"

    @output_guardrail
    async def reject(ctx, agent, output: str):
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=True)

    class Store(SQLiteThreadStore):
        attempted = False

        async def commit_model_reply(self, *args, **kwargs):
            if fault in ("after", "unreadable"):
                await super().commit_model_reply(*args, **kwargs)
            self.attempted = True
            raise TimeoutError("private write data")

        async def load_turn_state(self, *args, **kwargs):
            if self.attempted and fault == "unreadable":
                raise OSError("private read data")
            return await super().load_turn_state(*args, **kwargs)

    reports: list[Diagnostic] = []
    server = Server(
        Agent(
            name="test",
            tools=[record],
            output_guardrails=[reject] if fault == "guardrail" else [],
            model=ScriptedModel([
                [function_call("record", {}, call_id="id")],
                [assistant_message("Done")],
            ]),
        ),
        store=Store(path),
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("run")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    errors = [e async for e in stream if isinstance(e, ErrorEvent)]
    assert effects == [1]
    (event,) = errors
    assert not event.allow_retry
    assert event.message and "private" not in event.message
    assert {
        "after": "Reload",
        "unreadable": "Check",
        "before": "Check",
        "guardrail": "review",
    }[fault] in event.message
    report = reports[-1]
    assert report.request_id == stream.request_id and stream.request_id in event.message
    assert report.turn_id == stream.turn_id
    assert report.code is (
        FailureCode.GUARDRAIL if fault == "guardrail" else FailureCode.COMMIT
    )
    assert report.state == {
        "after": TurnState.COMPLETED,
        "before": TurnState.RUNNING,
    }.get(fault)
    assert report.recovery is {
        "after": Recovery.RELOAD,
        "guardrail": Recovery.REVIEW,
    }.get(fault, Recovery.VERIFY)
    if fault == "unreadable":
        assert reports[0].operation == "reconcile_turn"
        assert len(reports) == 2
    else:
        assert len(reports) == 1
    persisted = fault in ("after", "unreadable")
    expected = TurnState.COMPLETED if persisted else TurnState.FAILED
    assert stream.final_state is expected
    assert (
        await SQLiteThreadStore(path).load_turn_state(
            stream.thread_id, stream.turn_id, OWNER
        )
        is expected
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT count(*) FROM model_exchanges WHERE committed=1"
        ).fetchone()[0] == int(persisted)


def test_retry_requires_explicit_authorization():
    assert not StreamError(ErrorCode.STREAM_ERROR).allow_retry
    assert StreamError(ErrorCode.STREAM_ERROR, allow_retry=True).allow_retry
    assert CustomStreamError("Repeat safely", allow_retry=True).allow_retry
