import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore
from tests.helpers.server import DEFAULT_CONTEXT, EventServer
from turnspan.events import ThreadItemDoneEvent, ThreadStreamEvent
from turnspan.models import (
    Page,
    SDKHiddenContextItem,
    Thread,
    ThreadItem,
    ThreadMetadata,
    UserMessageTextContent,
)
from turnspan.operations import CreateThread
from turnspan.protocol import (
    BrowserMessage,
    encode_message,
    parse_request,
    to_operation,
)
from turnspan.server import StreamingResult
from turnspan.turns import Turn, UserMessageTurn


async def test_browser_and_python_share_conversation_commands(tmp_path: Path):
    request = parse_request(
        b'{"type":"threads.create","params":{"input":{"content":[{"type":"input_text",'
        b'"text":"Hi"}],"attachments":[],"inference_options":{}}}}'
    )
    command = to_operation(request)
    assert isinstance(command, CreateThread)
    received: list[Turn[RequestContext]] = []

    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        received.append(turn)
        return
        yield

    server = EventServer(SQLiteStore(tmp_path / "threads.sqlite"), responder=respond)
    for result in (
        await server.execute(CreateThread(input=command.input), DEFAULT_CONTEXT),
        await server.process(request, DEFAULT_CONTEXT),
    ):
        assert isinstance(result, StreamingResult)
        assert [event async for event in result]

    assert len(received) == 2
    for turn in received:
        assert isinstance(turn.input, UserMessageTurn)
        (content,) = turn.input.message.content
        assert isinstance(content, UserMessageTextContent)
        assert content.text == "Hi"


def test_wire_encoder_rejects_private_payloads_and_projects_public_threads():
    hidden = SDKHiddenContextItem(
        id="private",
        thread_id="thread",
        created_at=datetime.now(UTC),
        content="private",
    )
    with pytest.raises(ValueError, match="private thread item"):
        encode_message(ThreadItemDoneEvent(item=hidden))
    with pytest.raises(TypeError, match="public ChatKit reply"):
        encode_message(cast(BrowserMessage, hidden))
    with pytest.raises(RuntimeError, match="server-only"):
        encode_message(Page[ThreadItem](data=[hidden]))

    thread = Thread(
        id="thread",
        created_at=hidden.created_at,
        metadata={"private": True},
        items=Page[ThreadItem](data=[hidden]),
    )
    public = json.loads(encode_message(thread))
    assert public["items"]["data"] == []
    assert public["metadata"] == {}
    raw_thread = ThreadMetadata(id=thread.id, created_at=thread.created_at)
    with pytest.raises(TypeError, match="public ChatKit reply"):
        encode_message(cast(BrowserMessage, raw_thread))
