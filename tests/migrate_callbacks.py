"""Resume waiting and accepted browser calls written by the Turnspan 16 wheel."""

import argparse
import asyncio
import json
from importlib.metadata import version
from pathlib import Path
from typing import Literal
from unittest import TestCase

import httpx2
from agents import Agent, OpenAIResponsesModel, RunConfig, StopAtTools, function_tool
from agents.tool_context import ToolContext

from tests._types import RequestContext
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream
from tests.migrate_sqlite import OWNER, PRIVATE, consume, message
from turnspan.agents import AgentContext
from turnspan.errors import NotFoundError
from turnspan.models import ClientToolCallItem
from turnspan.operations import (
    AddUserMessage,
    ClientToolCallbackResult,
    CreateThread,
    ResumeClientTool,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState

type Mode = Literal["local", "responses"]


@function_tool
async def client_read(
    tool: ToolContext[AgentContext[RequestContext]], source: str
) -> None:
    tool.context.request_client_tool(tool, name="read", arguments={"source": source})


@function_tool
async def server_lookup() -> str:
    return PRIVATE


async def resume_once(
    app: Server[RequestContext],
    user: RequestContext,
    resume: ResumeClientTool,
    successor: str | None,
) -> None:
    with TestCase().assertRaises(NotFoundError):
        await app.execute(resume, OWNER)
    stream = await app.execute(resume, user)
    assert isinstance(stream, StreamingResult) and stream.turn_id
    if successor is not None:
        assert stream.turn_id == successor
    await consume(stream)
    replay = await app.execute(resume, user)
    assert isinstance(replay, StreamingResult) and replay.turn_id == stream.turn_id
    assert await consume(replay) == []


async def exercise(
    store: SQLiteThreadStore[RequestContext],
    memory: Mode,
    callback: Mode,
    accepted: bool,
    *,
    writing: bool,
) -> None:
    # Each owner has exactly one thread. Recover all IDs from the saved store.
    user = RequestContext(user_id=f"{memory}-{callback}-{accepted}")
    requests = []

    def provider(request: httpx2.Request):
        requests.append(json.loads(request.content))
        index = len(requests) + (0 if writing else 2)
        stream = (
            client_tool_stream("responses", index, '{"source":"example"}')
            if index == 2
            else responses_stream(index)
        )
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, text=stream
        )

    async with mock_client(provider) as client:
        agent = Agent[AgentContext[RequestContext]](
            name="Callbacks",
            model=OpenAIResponsesModel("synthetic", client),
            tools=[client_read, server_lookup],
            tool_use_behavior=StopAtTools(stop_at_tool_names=[client_read.name]),
        )

        # The saved continuation must win over a different new-worker default.
        default: Mode = (
            callback
            if writing
            else ("local" if callback == "responses" else "responses")
        )

        def server(policy: Mode):
            return Server(
                agent,
                store=store,
                memory=policy,
                client_tool_continuation=default,
                run_config=RunConfig(tracing_disabled=True),
            )

        app = server(memory)
        if writing:
            first = await app.execute(
                CreateThread(input=message("Earlier context")), user
            )
            assert isinstance(first, StreamingResult) and first.thread_id
            await consume(first)
            pending = await app.execute(
                AddUserMessage(
                    thread_id=first.thread_id, input=message("Consult tools")
                ),
                user,
            )
            assert isinstance(pending, StreamingResult)
            await consume(pending, TurnState.WAITING)
            assert requests[1].get("previous_response_id") == (
                "resp_1" if memory == "responses" else None
            )

        (thread,) = (await store.load_threads(10, None, "asc", user)).data
        items = await store.load_thread_items(thread.id, None, 10, "asc", user)
        (item,) = [i for i in items.data if isinstance(i, ClientToolCallItem)]
        resume = ResumeClientTool(
            thread_id=thread.id,
            result=ClientToolCallbackResult(
                item_id=item.id, output="browser observation"
            ),
        )
        if writing:
            if accepted:
                # Simulate losing the HTTP response before the first stream read.
                stream = await app.execute(resume, user)
                assert isinstance(stream, StreamingResult)
                await stream.aclose()
                assert stream.final_state is TurnState.ACCEPTED
            assert len(requests) == 2
            return

        saved = await store.load_client_tool_invocation(thread.id, item.id, user)
        assert (saved.continuation_turn_id is not None) is accepted
        await resume_once(app, user, resume, saved.continuation_turn_id)
        (continued,) = requests
        assert continued.get("previous_response_id") == (
            "resp_tool_2" if callback == "responses" else None
        )
        inputs = continued["input"]
        assert json.dumps(inputs).count("Earlier context") == int(callback == "local")
        outputs = [i for i in inputs if i.get("type") == "function_call_output"]
        assert len(outputs) == 2
        assert {i["call_id"]: i["output"] for i in outputs} == {
            "call_client_read_2": json.dumps("browser observation"),
            "call_server_lookup_2": PRIVATE,
        }
        if callback == "responses":
            assert inputs == outputs

        # Local replay must retain both outputs even after an ID-based resume.
        follow_up = await server("local").execute(
            AddUserMessage(thread_id=thread.id, input=message("Follow-up")), user
        )
        assert isinstance(follow_up, StreamingResult)
        await consume(follow_up)
        history = json.dumps(requests[1]["input"])
        for text in (
            "Earlier context",
            "Consult tools",
            PRIVATE,
            "browser observation",
            "Follow-up",
        ):
            assert history.count(text) == 1


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["write", "read"])
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    writing = args.phase == "write"
    if writing:
        assert version("openai-chatkit") == "1.6.6+turnspan.16"
        assert not args.database.exists()
    else:
        assert args.database.is_file()
    store = SQLiteThreadStore[RequestContext](args.database)
    for memory in ("local", "responses"):
        for callback in ("local", "responses"):
            for accepted in (False, True):
                await exercise(store, memory, callback, accepted, writing=writing)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=60))
