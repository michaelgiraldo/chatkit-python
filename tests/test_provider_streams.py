"""Chat Completions providers must keep parallel tool fragments separate."""

import json
from pathlib import Path
from typing import Literal

import httpx2
import pytest
from agents import Agent, OpenAIChatCompletionsModel, RunConfig, Runner, function_tool
from agents.tool_context import ToolContext

from tests._types import RequestContext
from tests.helpers.provider import chat_completions_stream, mock_client
from tests.test_native_history import OWNER, message, run
from turnspan.agents import AgentContext
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore


def _check_indexes(fragments: list[dict]) -> None:
    """Check a single choice before the model adapter combines its fragments."""
    ids: dict[int, str] = {}
    indexes: set[int] = set()
    for fragment in fragments:
        index = fragment.get("index")
        assert type(index) is int and index >= 0, "Missing or invalid tool call index"
        indexes.add(index)
        if (call_id := fragment.get("id")) is not None:
            assert isinstance(call_id, str) and call_id, "Empty or invalid tool call ID"
            current = ids.setdefault(index, call_id)
            assert current == call_id, "Different tool calls share an index"
    assert ids.keys() == indexes, "No tool call ID for a stream index"
    assert len(set(ids.values())) == len(ids), "A tool call ID changed indexes"


@pytest.mark.parametrize(
    ("fragment", "reason"),
    [
        ({"id": "call_b"}, "Missing or invalid"),
        ({"function": {"arguments": "}"}}, "Missing or invalid"),
        ({"index": -1, "id": "call_b"}, "Missing or invalid"),
        ({"index": 1, "id": ""}, "Empty or invalid"),
        ({"index": 1, "function": {"arguments": "}"}}, "No tool call ID"),
        ({"index": 0, "id": "call_b"}, "share an index"),
        ({"index": 1, "id": "call_a"}, "changed indexes"),
    ],
)
def test_incompatible_parallel_tool_fragments(fragment: dict, reason: str):
    # Reject ambiguous fixtures at the provider boundary. SDK failure modes vary.
    with pytest.raises(AssertionError, match=reason):
        _check_indexes([{"index": 0, "id": "call_a"}, fragment])


@pytest.mark.parametrize("mode", ["complete", "stream", "buffered"])
async def test_parallel_tool_arguments_and_outputs_stay_with_their_call(
    tmp_path: Path, mode: Literal["complete", "stream", "buffered"]
):
    expected = {"call_a": "north-1", "call_b": "south-2"}
    executed: list[tuple[str, str]] = []
    requests: list[list[dict]] = []

    @function_tool
    async def read(ctx: ToolContext[AgentContext[RequestContext]], station: str) -> str:
        executed.append((ctx.tool_call_id, station))
        return station

    def provider(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body.get("stream", False) is (mode != "complete")
        requests.append(body["messages"])
        first = len(requests) == 1
        finish = "tool_calls" if first else "stop"
        answer = {"role": "assistant", "content": "Received"}
        calls = [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "read",
                    "arguments": json.dumps({"station": station}),
                },
            }
            for call_id, station in expected.items()
        ]
        if mode == "complete":
            # An unfragmented call needs no stream index.
            reply = {"role": "assistant", "tool_calls": calls} if first else answer
            return httpx2.Response(
                200,
                json={
                    "id": f"chatcmpl_{len(requests)}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "synthetic",
                    "choices": [
                        {"index": 0, "message": reply, "finish_reason": finish}
                    ],
                },
            )

        if first:
            # Finish B before A. Only the index connects each suffix to its ID.
            fragments, endings = [], []
            for index, call in enumerate(calls):
                prefix, suffix = call["function"]["arguments"].split("-", 1)
                fragments.append({
                    **call,
                    "index": index,
                    "function": {"name": "read", "arguments": prefix + "-"},
                })
                endings.append({"index": index, "function": {"arguments": suffix}})
            fragments.extend(reversed(endings))
            _check_indexes(fragments)
            deltas = [{"role": "assistant"}, *[{"tool_calls": [f]} for f in fragments]]
        else:
            deltas = [answer]
        choices = [{"index": 0, "delta": d, "finish_reason": None} for d in deltas]
        choices.append({"index": 0, "delta": {}, "finish_reason": finish})
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=chat_completions_stream(len(requests), choices),
        )

    async with mock_client(provider) as client:
        agent = Agent[AgentContext[RequestContext]](
            name="Reader",
            tools=[read],
            model=OpenAIChatCompletionsModel(
                "synthetic", client, buffer_streamed_tool_calls=mode == "buffered"
            ),
        )
        config = RunConfig(tracing_disabled=True)
        if mode == "complete":
            await Runner.run(agent, "Read both stations", run_config=config)
        else:
            server = Server(
                agent,
                store=SQLiteThreadStore[RequestContext](tmp_path / "db"),
                run_config=config,
            )
            stream = await server.execute(
                CreateThread(input=message("Read both stations")), OWNER
            )
            assert isinstance(stream, StreamingResult)
            await run(stream)

    assert len(requests) == 2
    assert sorted(executed) == sorted(expected.items())
    assert sorted(
        (call["id"], json.loads(call["function"]["arguments"])["station"])
        for m in requests[1]
        for call in m.get("tool_calls", [])
    ) == sorted(expected.items())
    assert sorted(
        (m["tool_call_id"], m["content"]) for m in requests[1] if m["role"] == "tool"
    ) == sorted(expected.items())
