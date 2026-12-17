"""A browser callback belongs to its original exchange across worker restarts."""

import json
from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, ModelSettings, RunConfig, StopAtTools, function_tool, handoff
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.agents import AgentContext
from turnspan.operations import (
    AddUserMessage,
    ClientToolCallbackResult,
    CreateThread,
    ResumeClientTool,
    RetryResponse,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState

type Mode = Literal["local", "responses"]


@function_tool
async def read(tool: ToolContext[AgentContext[RequestContext]]) -> None:
    tool.context.request_client_tool(tool, name="read", arguments={})


def reader(model: ScriptedModel):
    return Agent(
        name="Reader",
        model=model,
        tools=[read],
        tool_use_behavior=StopAtTools(stop_at_tool_names=[read.name]),
    )


def worker(
    path: Path,
    agent: Agent,
    memory: Mode = "local",
    callback: Mode = "local",
    *,
    max_exchanges: int | None = None,
):
    return Server(
        agent,
        store=SQLiteThreadStore[RequestContext](path),
        memory=memory,
        max_exchanges=max_exchanges,
        client_tool_continuation=callback,
        run_config=RunConfig(tracing_disabled=True),
    )


async def start(server: Server) -> str:
    stream = await server.execute(
        CreateThread(input=message("Prior private question")), OWNER
    )
    assert isinstance(stream, StreamingResult) and stream.thread_id
    await run(stream)
    return stream.thread_id


async def resume(server: Server, thread: str, paused: StreamingResult, output: str):
    events = await run(paused, TurnState.WAITING)
    (item_id,) = [
        event.item.id
        for event in events
        if event.type == "thread.item.done" and event.item.type == "client_tool_call"
    ]
    resumed = await server.execute(
        ResumeClientTool(
            thread_id=thread,
            result=ClientToolCallbackResult(item_id=item_id, output=output),
        ),
        OWNER,
    )
    assert isinstance(resumed, StreamingResult)
    return resumed


@pytest.mark.parametrize("memory", ["local", "responses"])
@pytest.mark.parametrize("callback", ["local", "responses"])
async def test_chained_callbacks_fit_one_exchange_and_retry_from_original_parent(
    tmp_path: Path, memory: Mode, callback: Mode
):
    path = tmp_path / "history.db"
    model = ScriptedModel([
        ModelStep(output=[assistant_message("Prior answer")], response_id="resp_prior"),
        ModelStep(
            output=[function_call("read", {}, call_id="a")], response_id="resp_a"
        ),
        ModelStep(
            output=[function_call("read", {}, call_id="b")], response_id="resp_b"
        ),
        [assistant_message("Both received")],
        [assistant_message("Later answer")],
        [assistant_message("Replaced")],
    ])

    def reopen():
        return worker(path, reader(model), memory, callback)

    thread = await start(reopen())
    query = await reopen().execute(
        AddUserMessage(thread_id=thread, input=message("Read twice")), OWNER
    )
    assert isinstance(query, StreamingResult)
    second = await resume(reopen(), thread, query, "alpha")
    # Changing the new worker's default must not reinterpret a pending call.
    changed = worker(
        path, reader(model), memory, "local" if callback == "responses" else "responses"
    )
    await run(await resume(changed, thread, second, "bravo"))
    for index, parent in [(2, "resp_a"), (3, "resp_b")]:
        call = model.calls[index]
        assert call.previous_response_id == (
            parent if callback == "responses" else None
        )
        outputs = [
            json.loads(item["output"])
            for item in call.input
            if item.get("type") == "function_call_output"
        ]
        expected = ["alpha"] if index == 2 else ["alpha", "bravo"]
        assert outputs == (expected[-1:] if callback == "responses" else expected)

    # A one-exchange local window must replay both results together.
    local = worker(path, reader(model), max_exchanges=1)
    follow = await local.execute(
        AddUserMessage(thread_id=thread, input=message("Follow up")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    history = json.dumps(model.calls[4].input)
    assert "Prior" not in history
    for text in ("Read twice", "alpha", "bravo", "Both received", "Follow up"):
        assert history.count(text) == 1

    items = await local.store.load_thread_items(thread, None, 100, "asc", OWNER)
    _, question, _ = [item.id for item in items.data if item.type == "user_message"]
    retry = await reopen().execute(
        RetryResponse(thread_id=thread, item_id=question), OWNER
    )
    assert isinstance(retry, StreamingResult)
    await run(retry)
    original, retried = model.calls[1], model.calls[-1]
    assert original.previous_response_id == (
        "resp_prior" if memory == "responses" else None
    )
    assert retried.input == original.input
    assert retried.previous_response_id == original.previous_response_id
    model.assert_complete()


async def test_filtered_handoff_stays_filtered_through_callback(tmp_path: Path):
    path = tmp_path / "filtered.db"
    model = ScriptedModel([
        [assistant_message("Prior private answer")],
        [function_call("delegate", {}, call_id="transfer")],
        [function_call("read", {}, call_id="browser")],
        [assistant_message("Received")],
        [assistant_message("Continued")],
    ])
    thread = await start(worker(path, reader(model)))

    def filter_history(data):
        return data.clone(
            input_history=({"role": "user", "content": "Filtered request"},),
            new_items=(),
            pre_handoff_items=(),
            input_items=(),
        )

    router = Agent(
        name="Router",
        model=model,
        handoffs=[
            handoff(
                reader(model),
                input_filter=filter_history,
                tool_name_override="delegate",
            )
        ],
    )
    server = worker(path, router)
    paused = await server.execute(
        AddUserMessage(thread_id=thread, input=message("Private transfer")), OWNER
    )
    assert isinstance(paused, StreamingResult)
    await run(await resume(worker(path, reader(model)), thread, paused, "observation"))
    follow = await worker(path, reader(model)).execute(
        AddUserMessage(thread_id=thread, input=message("Continue")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    for call in model.calls[-2:]:
        history = json.dumps(call.input)
        assert "private" not in history.lower()
        assert history.count("Filtered request") == history.count("observation") == 1


@pytest.mark.parametrize("setting", ["store", "guardrail"])
async def test_saved_provider_callback_checks_new_local_worker_policy(
    tmp_path: Path, setting: str, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "changed-policy.db"
    model = ScriptedModel([
        [assistant_message("Earlier answer")],
        ModelStep(
            output=[function_call("read", {}, call_id="a")], response_id="resp_a"
        ),
        [assistant_message("Should never run")],
    ])
    origin = worker(path, reader(model), callback="responses")
    thread = await start(origin)
    paused = await origin.execute(
        AddUserMessage(thread_id=thread, input=message("Read")), OWNER
    )
    assert isinstance(paused, StreamingResult)
    agent = reader(model)
    if setting == "store":
        agent.model_settings = ModelSettings(store=False)
    else:
        agent.output_guardrails = [allow_text]
    resumed = await resume(worker(path, agent), thread, paused, "observation")
    await run(resumed, TurnState.FAILED)
    assert len(model.calls) == 2
    (record,) = [r for r in caplog.records if r.name == "turnspan"]
    assert vars(record)["turnspan_stage"] == "validate_policy"
