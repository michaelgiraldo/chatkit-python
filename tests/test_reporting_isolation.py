"""Instrumentation must never change a conversation's durable outcome."""

import asyncio
import logging
from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, RunConfig
from agents.testing import ModelStep, ScriptedModel, assistant_message

from tests.test_native_history import OWNER, allow_text, message
from turnspan import Server
from turnspan.operations import CreateThread
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState


class BrokenHandler(logging.Handler):
    def emit(self, record):
        raise RuntimeError("reporter unavailable")


@pytest.fixture
def broken_logger():
    logger = logging.getLogger("turnspan")
    handler = BrokenHandler()
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_model_timeout_survives_reporting_failure(
    broken_logger, tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    path = tmp_path / "failure.sqlite"
    outcomes = []

    async def timeout(_call):
        raise TimeoutError("provider unavailable")

    async def finished(turn, outcome):
        outcomes.append(outcome)

    model = ScriptedModel([ModelStep(responder=timeout)])
    server = Server(
        Agent(name="Test", model=model, output_guardrails=[allow_text]),
        store=SQLiteThreadStore(path),
        delivery=delivery,
        on_turn_finished=finished,
        run_config=RunConfig(tracing_disabled=True),
    )
    result = await server.execute(CreateThread(input=message("test")), OWNER)
    assert isinstance(result, StreamingResult) and result.thread_id and result.turn_id
    assert [event.type async for event in result].count("error") == 1
    assert result.final_state is TurnState.FAILED
    assert outcomes == [TurnOutcome.FAILED]
    reopened = SQLiteThreadStore(path)
    assert (
        await reopened.load_turn_state(result.thread_id, result.turn_id, OWNER)
        is TurnState.FAILED
    )


async def test_reporting_failure_preserves_admission_error(broken_logger, tmp_path):
    original = TimeoutError("input check timed out")

    async def fail(*args):
        raise original

    server = Server(
        Agent(name="Test", model=ScriptedModel([])),
        store=SQLiteThreadStore(tmp_path / "rejected.db"),
        prepare_user_message=fail,
    )
    with pytest.raises(TimeoutError) as raised:
        await server.execute(CreateThread(input=message("test")), OWNER)
    assert raised.value is original


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_failed_observer_cannot_replace_settled_result(
    broken_logger, tmp_path, error
):
    async def fail(*args):
        raise error("observer failed")

    server = Server(
        Agent(name="Test", model=ScriptedModel([[assistant_message("ok")]])),
        store=SQLiteThreadStore(tmp_path / "completed.db"),
        on_turn_finished=fail,
        run_config=RunConfig(tracing_disabled=True),
    )
    result = await server.execute(CreateThread(input=message("test")), OWNER)
    assert isinstance(result, StreamingResult)
    assert "error" not in [event.type async for event in result]
    assert result.final_state is TurnState.COMPLETED
