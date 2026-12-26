"""Exercise SDK run boundaries with the real runner and synthetic models."""

from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, ModelSettings, RunConfig, RunInputQueue
from agents.testing import ModelStep, ScriptedModel, assistant_message

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan import Server
from turnspan.diagnostics import Stage
from turnspan.errors import ConfigurationError
from turnspan.operations import AddUserMessage, CreateThread, ReadThread
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("reason", ["reasoning_deadline_exceeded", "other"])
async def test_provider_pause_is_neither_a_reply_nor_an_approval(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"], reason: str
):
    model = ScriptedModel([
        ModelStep(output=[assistant_message("unfinished")], checkpoint_reason=reason),
        [assistant_message("new reply")],
    ])
    reports = []
    server = Server(
        Agent(name="Test", model=model, output_guardrails=[allow_text]),
        store=SQLiteThreadStore[RequestContext](tmp_path / "pause.db"),
        run_config=RunConfig(tracing_disabled=True),
        delivery=delivery,
        on_diagnostic=reports.append,
    )
    stream = await server.execute(CreateThread(input=message("first")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id
    events = await run(stream, TurnState.FAILED)
    assert events[-1].type == "error"
    assert [r.stage for r in reports] == [Stage.VALIDATE_POLICY]
    assert reason not in str(reports)
    assert "unfinished" not in str(
        await server.execute(ReadThread(thread_id=stream.thread_id), OWNER)
    )
    if delivery == "reviewed_text":
        assert "unfinished" not in str(events)
    follow = await server.execute(
        AddUserMessage(thread_id=stream.thread_id, input=message("next")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    assert "unfinished" not in str(model.calls[-1].input)


@pytest.mark.parametrize("queued", [True, False])
def test_server_cannot_share_a_run_input_queue(tmp_path: Path, queued: bool):
    queue = RunInputQueue()
    if queued:
        queue.add_input("unadmitted")
    with pytest.raises(ConfigurationError, match="input_queue"):
        Server(
            Agent(name="Test"),
            store=SQLiteThreadStore[RequestContext](tmp_path / "live.db"),
            run_config=RunConfig(input_queue=queue),
        )


async def test_reusing_config_for_another_run_cannot_inject_input(tmp_path: Path):
    model = ScriptedModel([[assistant_message("one")], [assistant_message("two")]])
    config = RunConfig(tracing_disabled=True)
    server = Server(
        Agent(name="Test", model=model),
        store=SQLiteThreadStore[RequestContext](tmp_path / "live.db"),
        run_config=config,
    )
    config.input_queue = RunInputQueue()
    config.input_queue.add_input("unadmitted")
    stream = await server.execute(CreateThread(input=message("one")), OWNER)
    assert isinstance(stream, StreamingResult)
    await run(stream)
    assert len(model.calls) == 1
    assert "unadmitted" not in str(model.calls)


@pytest.mark.parametrize("override", [True, False])
def test_persistent_reasoning_requires_a_resumable_worker(
    tmp_path: Path, override: bool
):
    persistent = ModelSettings(
        reasoning={"experimental": {"persistent": {"deadline": "24h"}}}
    )
    with pytest.raises(ConfigurationError, match="Persistent reasoning"):
        Server(
            Agent(
                name="Test", model_settings=ModelSettings() if override else persistent
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "deadline.db"),
            run_config=RunConfig(model_settings=persistent if override else None),
        )
