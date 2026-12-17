"""An independent reading needs a new call ID even when its value is unchanged."""

import json
from typing import Literal

import httpx2
import pytest
from agents import (
    Agent,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
)
from openai.types.responses import ResponseInputItemParam

from tests.helpers.provider import (
    chat_completions_stream,
    mock_client,
    responses_stream,
)

type API = Literal["responses", "chat_completions"]


def _readings(ids: list[str]) -> list[ResponseInputItemParam]:
    history: list[ResponseInputItemParam] = []
    for number, call_id in enumerate(ids, 1):
        history.extend([
            {"role": "user", "content": f"Reading {number}"},
            {
                "type": "function_call",
                "name": "read",
                "arguments": "{}",
                "call_id": call_id,
            },
            {
                "type": "function_call_output",
                "call_id": call_id,
                "output": "steady" if number < 3 else "stale",
            },
        ])
    # A correction replaces an output without introducing another execution.
    history.extend([
        {"type": "function_call_output", "call_id": ids[-1], "output": "corrected"},
        {"role": "user", "content": "Summarize"},
    ])
    return history


def _check_provider_calls(history: list[ResponseInputItemParam]) -> None:
    # Catch invalid input before the SDK can normalize the transcript.
    ids = [
        item.get("call_id") for item in history if item.get("type") == "function_call"
    ]
    assert all(ids) and len(set(ids)) == len(ids), "Expected distinct provider call IDs"


@pytest.mark.parametrize("last_id", ["call_a", "call_b", ""])
def test_incompatible_call_ids_on_independent_readings(last_id: str):
    with pytest.raises(AssertionError, match="distinct provider call IDs"):
        _check_provider_calls(_readings(["call_a", "call_b", last_id]))


def _answer(api: API, stream: bool) -> httpx2.Response:
    message = {"role": "assistant", "content": "Received"}
    if api == "responses":
        if stream:
            data = responses_stream(1, model="synthetic")
        else:
            return httpx2.Response(
                200,
                json={
                    "id": "resp_example",
                    "created_at": 1,
                    "model": "synthetic",
                    "object": "response",
                    "status": "completed",
                    "parallel_tool_calls": True,
                    "tool_choice": "auto",
                    "tools": [],
                    "output": [],
                },
            )
    elif stream:
        data = chat_completions_stream(
            1,
            [
                {"index": 0, "delta": message, "finish_reason": None},
                {"index": 0, "delta": {}, "finish_reason": "stop"},
            ],
        )
    else:
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl_example",
                "object": "chat.completion",
                "created": 1,
                "model": "synthetic",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, text=data
    )


@pytest.mark.parametrize("api", ["responses", "chat_completions"])
@pytest.mark.parametrize("stream", [False, True])
async def test_replay_preserves_each_reading_and_replaces_only_the_stale_result(
    api: API, stream: bool
):
    # Treat IDs as opaque. Even the two equal readings differ by ID case.
    ids = ["call_a", "call_A", "call_c"]
    history = _readings(ids)
    _check_provider_calls(history)
    requests: list[list[dict]] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body.get("stream", False) is stream
        requests.append(body["input" if api == "responses" else "messages"])
        return _answer(api, stream)

    async with mock_client(provider) as client:
        adapter = (
            OpenAIResponsesModel if api == "responses" else OpenAIChatCompletionsModel
        )
        agent = Agent(name="Reader", model=adapter("synthetic", client))
        config = RunConfig(tracing_disabled=True)
        if stream:
            result = Runner.run_streamed(agent, history, run_config=config)
            async for _ in result.stream_events():
                pass
        else:
            await Runner.run(agent, history, run_config=config)

    (items,) = requests
    assert len(items) == 10
    for index, call_id in enumerate(ids):
        question, call, output = items[3 * index : 3 * index + 3]
        assert question["content"] == f"Reading {index + 1}"
        if api == "responses":
            assert call["type"] == "function_call"
            assert output["type"] == "function_call_output"
            assert call["call_id"] == output["call_id"] == call_id
            tool = call
            value = output["output"]
        else:
            (invocation,) = call["tool_calls"]
            assert output["role"] == "tool"
            assert invocation["id"] == output["tool_call_id"] == call_id
            tool = invocation["function"]
            value = output["content"]
        assert tool["name"] == "read" and json.loads(tool["arguments"]) == {}
        assert value == ("corrected" if index == 2 else "steady")
    assert items[-1]["content"] == "Summarize"
