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

from tests._types import RequestContext
from tests.helpers.server import DEFAULT_CONTEXT, decode_event, make_server
from turnspan.events import (
    AssistantMessageContentPartTextDelta,
    ProgressUpdateEvent,
    ThreadCreatedEvent,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
)
from turnspan.fastapi import ChatKitStreamingResponse, process_request
from turnspan.models import (
    AssistantMessageContent,
    AssistantMessageItem,
    InferenceOptions,
    Thread,
    ThreadItem,
    UserMessageInput,
    UserMessageTextContent,
    WidgetItem,
)
from turnspan.requests import (
    ThreadAddUserMessageParams,
    ThreadCreateParams,
    ThreadGetByIdParams,
    ThreadsAddUserMessageReq,
    ThreadsCreateReq,
    ThreadsGetByIdReq,
)
from turnspan.server import StreamingResult
from turnspan.turns import Turn, UserMessageTurn
from turnspan.widget_models import WidgetRoot
from turnspan.widget_stream import stream_widget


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
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": asgi_version},
        }
        result = await server.process(request, DEFAULT_CONTEXT)
        assert isinstance(result, StreamingResult)
        response = ObservedResponse(result)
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


@pytest.mark.parametrize("limit", [0, -1, True, float("nan"), float("inf"), 10**30])
async def test_send_timeout_is_validated_before_reading_or_opening_a_turn(limit):
    async def unread():
        raise AssertionError("unexpected body read")

    with make_server() as server:
        with pytest.raises(ValueError, match="send_timeout_seconds"):
            await process_request(
                server,
                Request({"type": "http"}, unread),
                DEFAULT_CONTEXT,
                send_timeout_seconds=limit,
            )


async def test_send_deadline_does_not_limit_time_waiting_for_a_model_event():
    async def events():
        await asyncio.sleep(0.04)
        yield ProgressUpdateEvent(text="Ready")

    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    frames = []

    async def send(message):
        frames.append(message)

    response = ChatKitStreamingResponse(
        StreamingResult(events()), send_timeout_seconds=0.01
    )
    await response({"type": "http"}, receive, send)
    assert frames[-1]["more_body"] is False
    assert decode_event(frames[1]["body"]) == ProgressUpdateEvent(text="Ready")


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


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
@pytest.mark.parametrize("send_error", [BrokenPipeError, ValueError])
async def test_http_send_failure_survives_secondary_cleanup_error(
    spec_version: str, send_error: type[Exception], caplog: pytest.LogCaptureFixture
):
    primary = send_error("Synthetic HTTP failure")
    closed = False

    async def events() -> AsyncIterator[ThreadStreamEvent]:
        nonlocal closed
        try:
            yield ProgressUpdateEvent(text="Working")
        finally:
            closed = True
            raise RuntimeError("Synthetic private cleanup detail")

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message.get("body"):
            raise primary

    response = ChatKitStreamingResponse(StreamingResult(events(), turn_id="test-turn"))
    scope: Scope = {"type": "http", "asgi": {"spec_version": spec_version}}
    if spec_version == "2.4" and isinstance(primary, BrokenPipeError):
        with pytest.raises(ClientDisconnect) as disconnected:
            await response(scope, receive, send)
        assert disconnected.value.__cause__ is primary
    else:
        with pytest.raises(send_error) as caught:
            await response(scope, receive, send)
        assert caught.value is primary
    assert closed
    records = [r for r in caplog.records if r.name == "turnspan"]
    if send_error is ValueError:
        send_record, record = records
        assert vars(send_record)["turnspan_stage"] == "chatkit-http-send"
        assert (
            vars(record)["turnspan_parent_failure_id"]
            == vars(send_record)["turnspan_failure_id"]
        )
    else:
        (record,) = records
    assert vars(record)["turnspan_stage"] == "close_interrupted_stream"
    assert vars(record)["turnspan_exception_type"] == "RuntimeError"
    assert vars(record)["turnspan_turn_id"] == "test-turn"
    assert record.exc_info is None
    assert "Synthetic private cleanup detail" not in caplog.text


@pytest.mark.parametrize(
    ("spec", "stop", "failing_task"),
    [
        ("2.3", "cancel", "send"),
        ("2.3", "disconnect", "send"),
        ("2.4", "cancel", "send"),
        ("2.4", "cancel", "disconnect"),
        ("2.4", "cancel_during_close", "disconnect"),
        ("2.4", "disconnect", "send"),
        ("2.4", "send_failure", "disconnect"),
    ],
)
async def test_http_task_cleanup_preserves_reason_for_stopping(
    spec: str, stop: str, failing_task: str, caplog: pytest.LogCaptureFixture
):
    listening = asyncio.Event()
    sending = asyncio.Event()
    allow_stop = asyncio.Event()
    cleaning = asyncio.Event()
    allow_cleanup = asyncio.Event()
    primary = ValueError("Synthetic delivery failure")

    async def fail_during_cleanup():
        cleaning.set()
        await allow_cleanup.wait()
        raise RuntimeError("Synthetic private cleanup detail")

    async def receive() -> Message:
        listening.set()
        try:
            if stop == "disconnect":
                await allow_stop.wait()
                return {"type": "http.disconnect"}
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if failing_task == "disconnect":
                await fail_during_cleanup()
            raise
        raise AssertionError("Unexpected receive")

    async def send(message: Message):
        if not message.get("body"):
            return
        sending.set()
        try:
            if stop == "cancel_during_close":
                await allow_stop.wait()
                return
            if stop == "send_failure":
                await allow_stop.wait()
                raise primary
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if failing_task == "send":
                await fail_during_cleanup()
            raise

    async def events():
        yield ProgressUpdateEvent(text="Working")

    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    unhandled = []
    response = ChatKitStreamingResponse(StreamingResult(events(), turn_id="test-turn"))
    scope: Scope = {"type": "http", "asgi": {"spec_version": spec}}
    async with asyncio.timeout(5):
        task = asyncio.create_task(response(scope, receive, send))
        loop.set_exception_handler(lambda _, context: unhandled.append(context))
        try:
            await listening.wait()
            await sending.wait()
            if stop == "cancel":
                task.cancel()
            else:
                allow_stop.set()
            await cleaning.wait()
            if stop in {"cancel", "cancel_during_close"}:
                task.cancel()
            allow_cleanup.set()
            if stop in {"cancel", "cancel_during_close"}:
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif stop == "send_failure":
                with pytest.raises(ValueError) as caught:
                    await task
                assert caught.value is primary
            else:
                await task
            await asyncio.sleep(0)
        finally:
            allow_cleanup.set()
            loop.set_exception_handler(previous_handler)

    assert unhandled == []
    records = [
        vars(r)["turnspan_event"] for r in caplog.records if r.name == "turnspan"
    ]
    if stop == "send_failure":
        (primary_report,) = [r for r in records if r.parent_failure_id is None]
        assert primary_report.exception_type == "ValueError"
        assert len(records) == 2
        assert any(r.parent_failure_id == primary_report.failure_id for r in records)
    else:
        assert len(records) == 1
    (record,) = [
        r
        for r in caplog.records
        if r.name == "turnspan" and vars(r)["turnspan_exception_type"] == "RuntimeError"
    ]
    assert vars(record)["turnspan_stage"] == f"chatkit-http-{failing_task}"
    assert vars(record)["turnspan_exception_type"] == "RuntimeError"
    assert vars(record)["turnspan_turn_id"] == "test-turn"
    assert record.exc_info is None
    assert "Synthetic private cleanup detail" not in caplog.text
