import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, nullcontext
from datetime import UTC, datetime
from typing import Literal

import pytest
from fastapi import FastAPI
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect, Request
from starlette.types import Message, Scope

from chatkit.events import (
    AssistantMessageContentPartTextDelta,
    ProgressUpdateEvent,
    ThreadCreatedEvent,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
)
from chatkit.fastapi import ChatKitStreamingResponse, process_request
from chatkit.models import (
    AssistantMessageContent,
    AssistantMessageItem,
    InferenceOptions,
    Thread,
    ThreadItem,
    UserMessageInput,
    UserMessageTextContent,
    WidgetItem,
)
from chatkit.requests import (
    ThreadAddUserMessageParams,
    ThreadCreateParams,
    ThreadGetByIdParams,
    ThreadsAddUserMessageReq,
    ThreadsCreateReq,
    ThreadsGetByIdReq,
)
from chatkit.server import StreamingResult
from chatkit.turns import Turn, UserMessageTurn
from chatkit.widget_models import WidgetRoot
from chatkit.widget_stream import stream_widget
from tests._types import RequestContext
from tests.helpers.server import DEFAULT_CONTEXT, decode_event, make_server


@pytest.mark.parametrize(
    ("asgi_version", "disconnect_at"),
    [("2.3", "read"), ("2.3", "send"), ("2.4", "read"), ("2.4", "send")],
)
async def test_http_disconnect_persists_partial_reply_and_allows_next_turn(
    asgi_version: str,
    disconnect_at: Literal["read", "send"],
    monkeypatch: pytest.MonkeyPatch,
):
    disconnect = asyncio.Event()
    stalled = asyncio.Event()
    finalized = asyncio.Event()
    event_hook_closed = asyncio.Event()
    streamed: list[ThreadStreamEvent] = []
    request_body = b""

    class ObservedResponse(ChatKitStreamingResponse):
        async def stream_events(
            self, result: StreamingResult
        ) -> AsyncIterator[ThreadStreamEvent]:
            try:
                async for event in result:
                    yield event
            finally:
                await asyncio.sleep(0)
                event_hook_closed.set()

    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        assert isinstance(turn.input, UserMessageTurn)
        if turn.input.message.content == [UserMessageTextContent(text="Continue")]:
            yield ThreadItemDoneEvent(
                item=AssistantMessageItem(
                    id="next-reply",
                    thread_id=thread.id,
                    created_at=datetime.now(UTC),
                    content=[AssistantMessageContent(text="Next reply")],
                )
            )
            return

        try:
            yield ThreadItemAddedEvent(
                item=AssistantMessageItem(
                    id="partial-reply",
                    thread_id=thread.id,
                    created_at=datetime.now(UTC),
                    content=[AssistantMessageContent(text="Partial")],
                )
            )
            yield ThreadItemUpdatedEvent(
                item_id="partial-reply",
                update=AssistantMessageContentPartTextDelta(
                    content_index=0, delta=" reply"
                ),
            )
            if disconnect_at == "read":
                disconnect.set()
            await stalled.wait()
        finally:
            await asyncio.sleep(0)
            finalized.set()

    async def receive() -> Message:
        nonlocal request_body
        if request_body:
            body, request_body = request_body, b""
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message["type"] == "http.response.body" and message["body"]:
            event = decode_event(message["body"])
            streamed.append(event)
            if disconnect_at == "send" and isinstance(event, ThreadItemUpdatedEvent):
                if asgi_version == "2.4":
                    raise BrokenPipeError("Synthetic client disconnect")
                disconnect.set()
                await stalled.wait()

    def message_input(text: str) -> UserMessageInput:
        return UserMessageInput(
            content=[UserMessageTextContent(text=text)],
            attachments=[],
            inference_options=InferenceOptions(),
        )

    with make_server(respond) as server:
        add_thread_item = server.store.add_thread_item

        async def add_thread_item_with_io(
            thread_id: str,
            item: ThreadItem,
            context: RequestContext,
            *,
            turn_id: str | None = None,
        ) -> None:
            # The in-memory SQLite fixture does not suspend during a write.
            await asyncio.sleep(0)
            await add_thread_item(thread_id, item, context, turn_id=turn_id)

        monkeypatch.setattr(server.store, "add_thread_item", add_thread_item_with_io)
        request = ThreadsCreateReq(
            params=ThreadCreateParams(input=message_input("Start"))
        )
        request_body = request.model_dump_json().encode()
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": asgi_version},
        }
        response = await process_request(
            server,
            Request(scope, receive),
            DEFAULT_CONTEXT,
            streaming_response=ObservedResponse,
        )
        expected_exit = (
            pytest.raises(ClientDisconnect)
            if asgi_version == "2.4" and disconnect_at == "send"
            else nullcontext()
        )
        async with asyncio.timeout(5):
            with expected_exit:
                await response(scope, receive, send)

        finalized_at_disconnect = finalized.is_set()
        assert event_hook_closed.is_set()
        assert any(isinstance(event, ThreadItemUpdatedEvent) for event in streamed)
        thread_id = next(
            event.thread.id
            for event in streamed
            if isinstance(event, ThreadCreatedEvent)
        )
        reload = ThreadsGetByIdReq(params=ThreadGetByIdParams(thread_id=thread_id))
        loaded = await server.process(reload, DEFAULT_CONTEXT)
        assert isinstance(loaded, Thread)
        partial_replies = [
            (item.id, item.content[0].text)
            for item in loaded.items.data
            if isinstance(item, AssistantMessageItem)
        ]

        followup = ThreadsAddUserMessageReq(
            params=ThreadAddUserMessageParams(
                thread_id=thread_id, input=message_input("Continue")
            )
        )
        next_turn = await server.process_streaming(followup)
        assert [
            (event.item.id, event.item.content[0].text)
            for event in next_turn
            if isinstance(event, ThreadItemDoneEvent)
            and isinstance(event.item, AssistantMessageItem)
        ] == [("next-reply", "Next reply")]
        assert (finalized_at_disconnect, partial_replies) == (
            True,
            [("partial-reply", "Partial reply")],
        )


@pytest.mark.parametrize("asgi_version", ["2.3", "2.4"])
async def test_http_stream_encodes_events_from_the_public_hook(asgi_version: str):
    hook_calls: list[StreamingResult] = []
    frames: list[bytes] = []

    async def original_events() -> AsyncIterator[ThreadStreamEvent]:
        yield ProgressUpdateEvent(text="Original")

    class ObservedResponse(ChatKitStreamingResponse):
        def stream_events(
            self, result: StreamingResult
        ) -> AsyncIterator[ThreadStreamEvent]:
            hook_calls.append(result)

            async def observed_events() -> AsyncIterator[ThreadStreamEvent]:
                async for event in result:
                    assert event == ProgressUpdateEvent(text="Original")
                    yield ProgressUpdateEvent(text="Observed")

            return observed_events()

        async def _stream_frames(self) -> AsyncIterator[bytes]:
            yield b"Obsolete framing hook"

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and message["body"]:
            frames.append(message["body"])

    result = StreamingResult(original_events())
    response = ObservedResponse(result)
    assert hook_calls == []
    scope: Scope = {"type": "http", "asgi": {"spec_version": asgi_version}}
    async with asyncio.timeout(5):
        await response(scope, receive, send)
    assert hook_calls == [result]
    assert [decode_event(frame) for frame in frames] == [
        ProgressUpdateEvent(text="Observed")
    ]


async def test_http_stream_completion_finishes_listener_before_background_work():
    listening = asyncio.Event()
    final_body = asyncio.Event()
    listener_closed = asyncio.Event()
    background_finished = asyncio.Event()

    async def receive() -> Message:
        listening.set()
        try:
            # A server may report a disconnect after a successful response.
            await final_body.wait()
            return {"type": "http.disconnect"}
        finally:
            listener_closed.set()

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and not message["more_body"]:
            final_body.set()

    async def events() -> AsyncIterator[ThreadStreamEvent]:
        await listening.wait()
        tasks = {task.get_name(): task for task in asyncio.all_tasks()}
        for name in (
            "chatkit-http-disconnect",
            "chatkit-http-stream",
            "chatkit-http-send",
        ):
            assert name in asyncio.format_call_graph(tasks[name])
        yield ProgressUpdateEvent(text="Done")

    async def background() -> None:
        assert listener_closed.is_set()
        assert not any(
            task.get_name().startswith("chatkit-http-") for task in asyncio.all_tasks()
        )
        await asyncio.sleep(0)
        background_finished.set()

    response = ChatKitStreamingResponse(StreamingResult(events()))
    response.background = BackgroundTask(background)
    scope: Scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}}
    async with asyncio.timeout(5):
        await response(scope, receive, send)
    assert final_body.is_set()
    assert background_finished.is_set()


@pytest.mark.parametrize("asgi_version", ["2.3", "2.4"])
async def test_http_disconnect_closes_widget_producer(asgi_version: str):
    disconnect = asyncio.Event()
    widget_sent = asyncio.Event()
    finalized = asyncio.Event()

    async def produce_widget():
        try:
            yield WidgetRoot(type="Card", children=[])
        finally:
            await asyncio.sleep(0)
            finalized.set()

    request_body = (
        ThreadsCreateReq(
            params=ThreadCreateParams(
                input=UserMessageInput(
                    content=[UserMessageTextContent(text="Show a card")],
                    attachments=[],
                    inference_options=InferenceOptions(),
                )
            )
        )
        .model_dump_json()
        .encode()
    )

    async def receive() -> Message:
        nonlocal request_body
        if request_body:
            body, request_body = request_body, b""
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message["type"] == "http.response.body" and message["body"]:
            event = decode_event(message["body"])
            if isinstance(event, ThreadItemAddedEvent) and isinstance(
                event.item, WidgetItem
            ):
                widget_sent.set()
                # Disconnect while the producer is still suspended at its yield.
                if asgi_version == "2.4":
                    raise BrokenPipeError("Synthetic client disconnect")
                disconnect.set()
                await asyncio.Event().wait()

    producer = produce_widget()

    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        async with aclosing(stream_widget(turn.thread, producer)) as events:
            async for event in events:
                yield event

    with make_server(respond) as server:
        app = FastAPI()

        @app.post("/chatkit")
        async def chatkit(request: Request):
            return await process_request(server, request, DEFAULT_CONTEXT)

        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": asgi_version},
            "method": "POST",
            "path": "/chatkit",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
        }
        expected_exit = (
            pytest.raises(ClientDisconnect) if asgi_version == "2.4" else nullcontext()
        )
        # Keep the producer alive until checking that the adapter closed it.
        async with asyncio.timeout(5), aclosing(producer):
            with expected_exit:
                await app(scope, receive, send)
            assert widget_sent.is_set()
            assert finalized.is_set()
