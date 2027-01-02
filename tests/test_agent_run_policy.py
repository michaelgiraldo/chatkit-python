"""Exercise SDK run boundaries with the real runner and synthetic models."""

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Literal

import httpx2
import pytest
from agents import (
    Agent,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    RunInputQueue,
    Usage,
)
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from openai.lib import rate_limit_retry_budget

from tests._types import RequestContext
from tests.helpers.provider import mock_client, responses_stream
from tests.test_approval_handoffs import pause, record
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


@pytest.mark.parametrize("memory", ["local", "responses"])
@pytest.mark.parametrize("global_settings", [False, True])
@pytest.mark.parametrize(
    "options",
    [
        {"extra_body": {"store": False}},
        {"extra_args": {"extra_body": {"conversation": "private"}}},
        {"extra_body": {"previous_response_id": "private"}},
        {"extra_args": {"conversation": "private"}},
        {"extra_body": {"input": "private"}},
        {"extra_body": {"messages": []}},
        {"extra_args": {"stream": False}},
        {"extra_body": {"tools": []}},
        {"extra_args": {"tool_choice": "none"}},
        {"extra_body": {"model": "private"}},
        {"extra_body": {"instructions": "private"}},
        {"extra_args": {"background": True}},
        {"extra_body": {"background": True}},
        {
            "extra_body": {
                "reasoning": {"experimental": {"persistent": {"deadline": "24h"}}}
            }
        },
        {"extra_body": ["private"]},
    ],
)
def test_provider_overrides_cannot_replace_turn_state(
    tmp_path: Path,
    memory: Literal["local", "responses"],
    global_settings: bool,
    options,
):
    unsafe = ModelSettings(**options)
    with pytest.raises(ConfigurationError, match="ModelSettings") as caught:
        Server(
            Agent(
                name="Test",
                model_settings=ModelSettings() if global_settings else unsafe,
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "settings.db"),
            run_config=RunConfig(model_settings=unsafe if global_settings else None),
            memory=memory,
        )
    assert "private" not in str(caught.value)


async def test_resolved_settings_preserve_extensions_and_provider_parent(
    tmp_path: Path,
):
    bodies = []

    def provider(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            text=responses_stream(len(bodies)),
            headers={"Content-Type": "text/event-stream"},
        )

    async with mock_client(provider) as client:
        server = Server(
            Agent(
                name="Test",
                model=OpenAIResponsesModel("gpt-6-luna", client),
                model_settings=ModelSettings(
                    store=False,
                    extra_body={"store": False},
                    extra_args={"background": True},
                ),
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "resolved.db"),
            memory="responses",
            run_config=RunConfig(
                tracing_disabled=True,
                model_settings=ModelSettings(
                    store=True,
                    extra_body={"metadata": {"purpose": "test"}},
                    extra_args={"background": False},
                ),
            ),
        )
        first = await server.execute(CreateThread(input=message("one")), OWNER)
        assert isinstance(first, StreamingResult) and first.thread_id
        await run(first)
        second = await server.execute(
            AddUserMessage(thread_id=first.thread_id, input=message("two")), OWNER
        )
        assert isinstance(second, StreamingResult)
        await run(second)
    assert [body.get("previous_response_id") for body in bodies] == [None, "resp_1"]
    for body in bodies:
        assert body["store"] is True and body["stream"] is True
        assert body["background"] is False
        assert body["metadata"] == {"purpose": "test"}


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), True, "5"])
def test_invalid_budget_fails_at_setup(tmp_path: Path, value):
    with pytest.raises(ConfigurationError, match="rate_limit_retry_budget_seconds"):
        Server(
            Agent(name="Test"),
            store=SQLiteThreadStore[RequestContext](tmp_path / "budget.db"),
            rate_limit_retry_budget_seconds=value,
        )


@pytest.mark.parametrize(
    ("status", "budget", "outer", "succeeds"),
    [
        (429, None, None, True),
        (429, 5, None, True),
        (429, 0, None, False),
        (429, 5, 0, False),
        (503, 0, None, True),
    ],
)
async def test_retry_budget_only_limits_openai_rate_limits(
    tmp_path: Path,
    status: int,
    budget: float | None,
    outer: float | None,
    succeeds: bool,
):
    attempts = []

    def provider(request):
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx2.Response(
                status,
                json={"error": {"message": "wait"}},
                headers={"Retry-After": "0.01"},
            )
        return httpx2.Response(
            200, text=responses_stream(1), headers={"Content-Type": "text/event-stream"}
        )

    outcomes = []
    async with mock_client(provider).with_options(max_retries=1) as client:
        server = Server(
            Agent(name="Test", model=OpenAIResponsesModel("gpt-6-luna", client)),
            store=SQLiteThreadStore[RequestContext](tmp_path / "budget.db"),
            run_config=RunConfig(tracing_disabled=True),
            rate_limit_retry_budget_seconds=budget,
            on_request_finished=outcomes.append,
        )
        with rate_limit_retry_budget(outer) if outer is not None else nullcontext():
            stream = await server.execute(CreateThread(input=message("hello")), OWNER)
            assert isinstance(stream, StreamingResult)
            await run(stream, TurnState.COMPLETED if succeeds else TurnState.FAILED)
    assert len(attempts) == (2 if succeeds else 1)
    assert outcomes[-1].model_responses == int(succeeds)


async def test_model_usage_counts_new_responses_only_across_restart(tmp_path: Path):
    outcomes = []

    def reopen(step):
        return Server(
            Agent(name="Test", model=ScriptedModel([step]), tools=[record]),
            store=SQLiteThreadStore[RequestContext](tmp_path / "usage.db"),
            run_config=RunConfig(tracing_disabled=True),
            on_request_finished=outcomes.append,
        )

    server = reopen(
        ModelStep(
            output=[function_call("record", {}, call_id="record")],
            usage=Usage(input_tokens=11, output_tokens=5),
        )
    )
    thread, turn = await pause(server)
    stopped = outcomes[-1]
    worker = reopen(
        ModelStep(
            output=[assistant_message("secret reply")],
            usage=Usage(input_tokens=17, output_tokens=2),
        )
    )
    (review,) = await worker.pending_reviews(
        thread, turn, OWNER, summarize=lambda _: "Record"
    )
    await run(await worker.resume_approval(thread, turn, {review: True}, OWNER))
    resumed = outcomes[-1]
    assert [
        (o.model_responses, o.input_tokens, o.output_tokens) for o in (stopped, resumed)
    ] == [(1, 11, 5), (1, 17, 2)]
    await worker.execute(ReadThread(thread_id=thread), OWNER)
    read = outcomes[-1].to_dict()
    assert (read["model_responses"], read["input_tokens"], read["output_tokens"]) == (
        0,
        0,
        0,
    )
    assert "secret reply" not in str(outcomes)
