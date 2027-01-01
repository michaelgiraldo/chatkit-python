import asyncio
import gc
import json
import logging
import weakref
from collections.abc import Iterator
from datetime import timedelta
from typing import Annotated

import pytest
from agents import Agent
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from starlette.requests import ClientDisconnect

from tests._types import RequestContext
from tests.helpers.mock_store import seed_thread
from tests.helpers.server import DEFAULT_CONTEXT, decode_event, make_server
from tests.helpers.storage_contract import make_thread
from turnspan.actions import IncomingAction
from turnspan.errors import (
    InvalidOperationError,
    InvalidRequestError,
    UnsupportedOperationError,
)
from turnspan.events import (
    ClientEffectEvent,
    ErrorEvent,
    ProgressUpdateEvent,
    SyncCustomActionResponse,
    ThreadCreatedEvent,
)
from turnspan.fastapi import (
    ChatKitStreamingResponse,
    chatkit_openapi,
    invalid_request_response,
    process_operation,
    process_request,
)
from turnspan.models import (
    AssistantMessageContent,
    AssistantMessageItem,
    HiddenContextItem,
    Page,
    SDKHiddenContextItem,
    StructuredInputItem,
    ThreadItem,
    ThreadMetadata,
    TranscriptionResult,
    WidgetItem,
)
from turnspan.operations import StreamWidgetAction
from turnspan.protocol import encode_message, encode_sse, parse_request
from turnspan.server import Server, StreamingResult
from turnspan.turns import PreviewWidget, ReplaceWidget, TurnOutcome, TurnState
from turnspan.widgets import Card, Text


def make_client(
    server: Server[RequestContext], *, raise_server_exceptions: bool = True
) -> TestClient:
    app = FastAPI()

    @app.post("/chatkit")
    async def chatkit(request: Request) -> Response:
        return await process_request(server, request, DEFAULT_CONTEXT)

    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_server() as server, make_client(server) as test_client:
        yield test_client


def _current_user_id(request: Request) -> str:
    if not request.app.state.signed_in:
        raise HTTPException(401)
    return DEFAULT_CONTEXT.user_id


type UserId = Annotated[str, Depends(_current_user_id)]


def test_annotated_owner_dependency_runs_before_chatkit_parses_the_body():
    app = FastAPI()
    app.state.signed_in = False

    with make_server() as server:

        @app.post("/chatkit", openapi_extra=chatkit_openapi())
        async def chatkit(
            request: Request, user_id: Annotated[UserId, "Authenticated thread owner"]
        ) -> Response:
            return await process_request(
                server, request, RequestContext(user_id=user_id)
            )

        with TestClient(app) as client:
            route = client.get("/openapi.json").json()["paths"]["/chatkit"]["post"]
            assert not route.get("parameters")
            assert client.post("/chatkit", content=b"{").status_code == 401
            app.state.signed_in = True
            assert client.post("/chatkit", content=b"{").status_code == 400
            example = route["requestBody"]["content"]["application/json"]["example"]
            result = client.post("/chatkit", json=example)
            assert result.status_code == 200
            assert result.json()["data"] == []


def test_chatkit_route_releases_discarded_app_and_owner_override():
    def serve():
        app = FastAPI()

        async def owner() -> str:
            return DEFAULT_CONTEXT.user_id

        app.dependency_overrides[_current_user_id] = owner
        with make_server() as server:

            @app.post("/chatkit", openapi_extra=chatkit_openapi())
            async def chatkit(request: Request, user_id: UserId) -> Response:
                return await process_request(
                    server, request, RequestContext(user_id=user_id)
                )

            with TestClient(app) as client:
                body = {"type": "threads.list", "params": {}}
                assert client.post("/chatkit", json=body).status_code == 200

        return weakref.ref(app), weakref.ref(owner)

    app, override = serve()
    gc.collect()
    assert override() is None
    assert app() is None


type Scopes = list[str]


def test_aliased_repeated_headers_reach_app_policy_before_dispatch():
    app = FastAPI()

    with make_server() as server:

        @app.post("/chatkit", openapi_extra=chatkit_openapi())
        async def chatkit(
            request: Request, scope: Annotated[Scopes, Header()]
        ) -> Response:
            if scope != ["read", "write"]:
                raise HTTPException(403)
            return await process_request(server, request, DEFAULT_CONTEXT)

        with TestClient(app) as client:
            body = {"type": "threads.list", "params": {}}
            denied = client.post("/chatkit", headers={"scope": "read"}, json=body)
            assert denied.status_code == 403
            headers = [("scope", "read"), ("scope", "write")]
            allowed = client.post("/chatkit", headers=headers, json=body)
            assert allowed.status_code == 200


def test_feedback_without_handler_is_a_noop(client: TestClient):
    response = client.post(
        "/chatkit",
        json={
            "type": "items.feedback",
            "params": {"thread_id": "no-thread", "item_ids": [], "kind": "positive"},
        },
    )
    assert response.status_code == 200
    assert response.json() == {}


async def test_feedback_only_reaches_app_for_visible_items_in_callers_thread():
    calls = []
    thread = make_thread("feedback")
    other = make_thread("unrelated")
    peer = make_thread("second-thread")

    def record(thread_id, item_ids, kind, context):
        calls.append((thread_id, item_ids, kind, context))

    with make_server(handle_feedback=record) as server, make_client(server) as http:

        def submit(thread_id, item_ids):
            return http.post(
                "/chatkit",
                json={
                    "type": "items.feedback",
                    "params": {
                        "thread_id": thread_id,
                        "item_ids": item_ids,
                        "kind": "positive",
                    },
                },
            )

        for owner, target in (
            (DEFAULT_CONTEXT, thread),
            (DEFAULT_CONTEXT, peer),
            (RequestContext(user_id="another-owner"), other),
        ):
            await seed_thread(server.store, target, owner)
            await server.store.add_thread_item(
                target.id,
                AssistantMessageItem(
                    id=f"reply-{target.id}",
                    thread_id=target.id,
                    created_at=target.created_at,
                    content=[AssistantMessageContent(text="Example")],
                ),
                owner,
            )
        await server.store.add_thread_item(
            thread.id,
            AssistantMessageItem(
                id="second-reply",
                thread_id=thread.id,
                created_at=thread.created_at,
                content=[AssistantMessageContent(text="Follow-up")],
            ),
            DEFAULT_CONTEXT,
        )
        for hidden_type in (HiddenContextItem, SDKHiddenContextItem):
            await server.store.add_thread_item(
                thread.id,
                hidden_type(
                    id=hidden_type.__name__,
                    thread_id=thread.id,
                    created_at=thread.created_at,
                    content="Synthetic context",
                ),
                DEFAULT_CONTEXT,
            )

        visible = f"reply-{thread.id}"
        for thread_id, item_ids in (
            (thread.id, [visible, "absent"]),
            (thread.id, [visible, HiddenContextItem.__name__]),
            (thread.id, [SDKHiddenContextItem.__name__]),
            (thread.id, [f"reply-{peer.id}"]),
            (other.id, [f"reply-{other.id}"]),
            (other.id, []),
            ("missing", []),
        ):
            response = submit(thread_id, item_ids)
            assert response.status_code == 404
            assert response.json() == {"detail": "ChatKit resource not found."}
        assert calls == []
        selected = ["second-reply", visible, "second-reply"]
        assert submit(thread.id, selected).status_code == 200
        assert submit(thread.id, []).status_code == 200
        assert calls == [
            (thread.id, selected, "positive", DEFAULT_CONTEXT),
            (thread.id, [], "positive", DEFAULT_CONTEXT),
        ]


def test_process_request_streams_and_returns_json(client: TestClient):
    streamed = client.post(
        "/chatkit",
        json={
            "type": "threads.create",
            "params": {
                "input": {
                    "content": [{"type": "input_text", "text": "Hello"}],
                    "attachments": [],
                    "inference_options": {},
                }
            },
        },
    )
    assert streamed.status_code == 200
    assert streamed.headers["content-type"].startswith("text/event-stream")
    assert streamed.headers["cache-control"] == "no-store"
    assert streamed.headers["x-accel-buffering"] == "no"
    first_event = decode_event(streamed.content.splitlines()[0])
    assert isinstance(first_event, ThreadCreatedEvent)

    loaded = client.post(
        "/chatkit",
        json={
            "type": "threads.get_by_id",
            "params": {"thread_id": first_event.thread.id},
        },
    )
    assert loaded.status_code == 200
    assert loaded.headers["content-type"] == "application/json"
    assert loaded.json()["id"] == first_event.thread.id
    assert loaded.headers["cache-control"] == "no-store"
    assert "x-accel-buffering" not in loaded.headers


def test_process_request_rejects_malformed_json(client: TestClient):
    invalid_json = '{"type": "example-private-input"'
    response = client.post(
        "/chatkit", content=invalid_json, headers={"content-type": "application/json"}
    )

    assert response.status_code == 400
    assert response.json()["detail"]
    assert "example-private-input" not in response.text


@pytest.mark.parametrize("parse_in_app", [False, True])
@pytest.mark.parametrize(
    ("invalid_body", "status"),
    [
        ('{"type": "example-private-input"', 400),
        ('{"type":"example-private-input","params":{}}', 422),
    ],
)
def test_adapters_render_invalid_request_from_server(
    monkeypatch: pytest.MonkeyPatch, parse_in_app: bool, invalid_body: str, status: int
):
    app = FastAPI()

    async def reject_operation(_operation, _context):
        parse_request(invalid_body)
        pytest.fail("The secondary request should fail validation")

    with make_server() as server:
        monkeypatch.setattr(server, "process", reject_operation)

        @app.post("/chatkit")
        async def chatkit(request: Request) -> Response:
            if parse_in_app:
                operation = parse_request(await request.body())
                return await process_operation(server, operation, DEFAULT_CONTEXT)
            return await process_request(server, request, DEFAULT_CONTEXT)

        with TestClient(app) as client:
            response = client.post(
                "/chatkit", json={"type": "threads.list", "params": {}}
            )

    assert response.status_code == status
    assert "example-private-input" not in response.text
    if status == 400:
        assert response.json() == {"detail": "Malformed JSON request body."}
    else:
        (issue,) = response.json()["detail"]
        assert issue["type"] == "union_tag_invalid"
        assert issue["location"] == ["type"]


@pytest.mark.parametrize("reply", ["durable", "preview", "empty"])
async def test_sync_widget_reply_visibility(reply: str):
    thread = make_thread()
    sender = WidgetItem(
        id="widget",
        thread_id=thread.id,
        created_at=thread.created_at,
        widget=Card(children=[Text(value="Ready")]).build(),
    )
    updated = sender.model_copy(
        update={"widget": Card(children=[Text(value="Done")]).build()}
    )
    replies = {
        "durable": ReplaceWidget(sender, updated.widget),
        "preview": PreviewWidget(sender, updated.widget),
        "empty": None,
    }
    result = replies[reply]
    with (
        make_server(
            sync_action_callback=lambda *_: result, sync_action_name="confirm"
        ) as server,
        make_client(server) as client,
    ):
        await seed_thread(server.store, thread, DEFAULT_CONTEXT)
        await server.store.add_thread_item(thread.id, sender, DEFAULT_CONTEXT)
        response = client.post(
            "/chatkit",
            json={
                "type": "threads.sync_custom_action",
                "params": {
                    "thread_id": thread.id,
                    "item_id": sender.id,
                    "action": {"type": "confirm"},
                },
            },
        )

    assert response.status_code == 200
    if reply != "empty":
        assert response.json() == {
            "updated_item": updated.model_dump(mode="json", exclude_none=True)
        }
    else:
        assert response.json() == {}


@pytest.mark.parametrize("item_type", [HiddenContextItem, SDKHiddenContextItem])
def test_encoder_excludes_hidden_items_in_sync_browser_results(item_type):
    thread = make_thread()
    hidden = item_type(
        id="private",
        thread_id=thread.id,
        created_at=thread.created_at,
        content="Private note",
    )
    assert encode_message(SyncCustomActionResponse(updated_item=hidden)) == b"{}"


def test_app_can_use_chatkit_streaming_response_with_direct_server_processing():
    app = FastAPI()

    with make_server() as server:

        @app.post("/chatkit")
        async def chatkit(request: Request) -> Response:
            try:
                operation = parse_request(await request.body())
            except InvalidRequestError as error:
                return invalid_request_response(error)
            result = await server.process(operation, DEFAULT_CONTEXT)
            if isinstance(result, StreamingResult):
                response = ChatKitStreamingResponse(result)
                response.headers["cache-control"] = "private, no-store"
                return response
            return Response(
                content=encode_message(result), media_type="application/json"
            )

        with TestClient(app) as client:
            streamed = client.post(
                "/chatkit",
                json={
                    "type": "threads.create",
                    "params": {
                        "input": {
                            "content": [{"type": "input_text", "text": "Hello"}],
                            "attachments": [],
                            "inference_options": {},
                        }
                    },
                },
            )
            assert streamed.status_code == 200
            assert streamed.headers["cache-control"] == "private, no-store"
            event = decode_event(streamed.content.splitlines()[0])
            assert isinstance(event, ThreadCreatedEvent)

            loaded = client.post(
                "/chatkit",
                json={
                    "type": "threads.get_by_id",
                    "params": {"thread_id": event.thread.id},
                },
            )
            assert loaded.status_code == 200
            assert "cache-control" not in loaded.headers
            assert loaded.json()["id"] == event.thread.id

            invalid = client.post("/chatkit", content="{")
            assert invalid.status_code == 400
            assert invalid.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "text",
    ["Received data: example", "one\r\nid: 2\n\nevent: end\x00", "new\u2028line"],
)
def test_sse_frame_keeps_multiline_text_in_one_data_field(text: str):
    event = ProgressUpdateEvent(text=text)
    frame = encode_sse(event)
    assert frame.count(b"\n") == 2
    assert b"\r" not in frame
    assert decode_event(frame) == event


def test_process_request_reports_invalid_fields_without_echoing_values(
    client: TestClient,
):
    response = client.post(
        "/chatkit",
        json={
            "type": "threads.get_by_id",
            "params": {"thread_id": {"value": "example-private-input"}},
        },
    )

    assert response.status_code == 422
    (issue,) = response.json()["detail"]
    assert issue["location"][-2:] == ["params", "thread_id"]
    assert issue["type"] == "string_type"
    assert issue["message"]
    assert "example-private-input" not in response.text


def test_process_request_reports_unknown_operation_without_echoing_value(
    client: TestClient,
):
    response = client.post(
        "/chatkit", json={"type": "example-private-input", "params": {}}
    )

    assert response.status_code == 422
    (issue,) = response.json()["detail"]
    assert "operation" in issue["message"]
    assert "example-private-input" not in response.text


def test_process_request_reports_missing_operation(client: TestClient):
    response = client.post("/chatkit", json={})

    assert response.status_code == 422
    (issue,) = response.json()["detail"]
    assert issue["location"] == ["type"]
    assert issue["type"] == "union_tag_not_found"


@pytest.mark.parametrize(
    "operation", ["threads.custom_action", "threads.sync_custom_action"]
)
def test_process_request_rejects_missing_action_name(
    client: TestClient, operation: str
):
    response = client.post(
        "/chatkit",
        json={
            "type": operation,
            "params": {"thread_id": "example-thread", "action": {}},
        },
    )

    assert response.status_code == 422
    (issue,) = response.json()["detail"]
    assert issue["location"][-3:] == ["params", "action", "type"]
    assert issue["type"] == "missing"


def test_process_request_keeps_invalid_answer_keys_out_of_response(client: TestClient):
    response = client.post(
        "/chatkit",
        json={
            "type": "threads.add_structured_input",
            "params": {
                "thread_id": "example-thread",
                "item_id": "example-item",
                "input": {"answers": {"example-private-question-id": "invalid"}},
            },
        },
    )

    assert response.status_code == 422
    (issue,) = response.json()["detail"]
    assert issue["location"][-3:] == ["params", "input", "answers"]
    assert "example-private-question-id" not in response.text


def test_process_request_reports_missing_thread(client: TestClient):
    response = client.post(
        "/chatkit",
        json={"type": "threads.get_by_id", "params": {"thread_id": "example-missing"}},
    )

    assert response.status_code == 404
    assert response.json()["detail"]
    assert "example-missing" not in response.text


async def test_browser_reopens_thread_and_continues_from_first_page_cursor():
    thread = make_thread()
    visible_ids = [f"message-{i:02}" for i in range(1, 26)]
    with make_server() as server, make_client(server) as client:
        await seed_thread(server.store, thread, DEFAULT_CONTEXT)
        for index, item_id in enumerate(visible_ids, start=1):
            message = AssistantMessageItem(
                id=item_id,
                thread_id=thread.id,
                created_at=thread.created_at + timedelta(seconds=index),
                content=[AssistantMessageContent(text=f"Reply {index}")],
            )
            await server.store.add_thread_item(thread.id, message, DEFAULT_CONTEXT)
        for second, note_type in (
            (19.5, HiddenContextItem),
            (20.5, SDKHiddenContextItem),
        ):
            note = note_type(
                id=f"private-{second}",
                thread_id=thread.id,
                created_at=thread.created_at + timedelta(seconds=second),
                content="Private note",
            )
            await server.store.add_thread_item(thread.id, note, DEFAULT_CONTEXT)

        opened = client.post(
            "/chatkit",
            json={"type": "threads.get_by_id", "params": {"thread_id": thread.id}},
        )
        assert opened.status_code == 200
        loaded = opened.json()
        assert loaded["id"] == thread.id
        assert loaded["title"] == thread.title
        first = loaded["items"]
        assert [item["id"] for item in first["data"]] == visible_ids[:20]
        assert first["has_more"] is True
        assert first["after"]

        continued = client.post(
            "/chatkit",
            json={
                "type": "items.list",
                "params": {
                    "thread_id": thread.id,
                    "after": first["after"],
                    "order": "asc",
                    "limit": 9999,
                },
            },
        )
        assert continued.status_code == 200
        last = continued.json()
        assert [item["id"] for item in last["data"]] == visible_ids[20:]
        assert last["has_more"] is False
        assert "after" not in last
        for response in (opened, continued):
            assert "private-" not in response.text
            assert "Private note" not in response.text


@pytest.mark.parametrize("operation", ["items.list", "threads.get_by_id"])
@pytest.mark.parametrize("item_type", [HiddenContextItem, SDKHiddenContextItem])
async def test_history_rejects_a_store_page_containing_hidden_items(
    operation, item_type, monkeypatch: pytest.MonkeyPatch
):
    thread = make_thread()
    item = item_type(
        id="private-item-id",
        thread_id=thread.id,
        created_at=thread.created_at,
        content="private contents",
    )
    visibility_requests = []

    async def broken_page(*args, include_hidden=True, **kwargs):
        visibility_requests.append(include_hidden)
        return Page[ThreadItem](data=[item], has_more=True, after=item.id)

    with (
        make_server() as server,
        make_client(server, raise_server_exceptions=False) as client,
    ):
        await seed_thread(server.store, thread, DEFAULT_CONTEXT)
        monkeypatch.setattr(server.store, "load_thread_items", broken_page)
        response = client.post(
            "/chatkit", json={"type": operation, "params": {"thread_id": thread.id}}
        )

    assert visibility_requests == [False]
    assert response.status_code == 500
    assert item.id not in response.text
    assert item.content not in response.text


@pytest.mark.parametrize("state", [TurnState.ACCEPTED, TurnState.RUNNING])
async def test_older_form_conflicts_only_while_newer_reply_is_active(state: TurnState):
    thread = make_thread()
    form = StructuredInputItem(
        id="first-form", thread_id=thread.id, created_at=thread.created_at, inputs=[]
    )
    submission = {
        "type": "threads.add_structured_input",
        "params": {
            "thread_id": thread.id,
            "item_id": form.id,
            "input": {"status": "skipped"},
        },
    }
    ctx = DEFAULT_CONTEXT
    with make_server() as server, make_client(server) as client:
        store = server.store
        await store.begin_turn(thread.id, "first", ctx, create_thread=thread)
        await store.start_turn(thread.id, "first", ctx)
        await store.add_thread_item(thread.id, form, ctx, turn_id="first")
        await store.finish_turn(thread.id, "first", TurnOutcome.WAITING, ctx)
        await store.begin_turn(thread.id, "newer", ctx)
        if state is TurnState.RUNNING:
            await store.start_turn(thread.id, "newer", ctx)

        response = client.post("/chatkit", json=submission)
        assert response.status_code == 409
        assert await store.load_item(thread.id, form.id, ctx) == form
        assert await store.load_turn_state(thread.id, "newer", ctx) is state

        if state is TurnState.ACCEPTED:
            await store.start_turn(thread.id, "newer", ctx)
        await store.finish_turn(thread.id, "newer", TurnOutcome.COMPLETED, ctx)
        assert client.post("/chatkit", json=submission).status_code == 200
        assert await store.load_item(thread.id, form.id, ctx) == form.model_copy(
            update={"status": "skipped"}
        )


def test_streaming_request_resolves_thread_before_sending_headers(client: TestClient):
    response = client.post(
        "/chatkit",
        json={
            "type": "threads.add_user_message",
            "params": {
                "thread_id": "example-missing",
                "input": {
                    "content": [{"type": "input_text", "text": "Hello"}],
                    "attachments": [],
                    "inference_options": {},
                },
            },
        },
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "ChatKit resource not found."}


@pytest.mark.parametrize(
    "result",
    [
        "example",
        {"output": None},
        {"item_id": "tool"},
        {"item_id": "", "output": None},
        {"item_id": "  ", "output": None},
        {"item_id": "tool", "output": None, "unexpected": "value"},
    ],
)
def test_tool_output_requires_a_correlated_envelope(client: TestClient, result: object):
    response = client.post(
        "/chatkit",
        json={
            "type": "threads.add_client_tool_output",
            "params": {"thread_id": "example-thread", "result": result},
        },
    )
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/json"
    for issue in response.json()["detail"]:
        envelope = ["threads.add_client_tool_output", "params", "result"]
        assert issue["location"][:3] == envelope
        if issue["type"] == "extra_forbidden":
            assert issue["location"] == envelope


def test_tool_output_requires_a_pending_call_before_sending_headers(client: TestClient):
    created = client.post(
        "/chatkit",
        json={
            "type": "threads.create",
            "params": {
                "input": {
                    "content": [{"type": "input_text", "text": "Hello"}],
                    "attachments": [],
                    "inference_options": {},
                },
            },
        },
    )
    event = decode_event(created.content.splitlines()[0])
    assert isinstance(event, ThreadCreatedEvent)
    response = client.post(
        "/chatkit",
        json={
            "type": "threads.add_client_tool_output",
            "params": {
                "thread_id": event.thread.id,
                "result": {"item_id": "unknown-tool", "output": None},
            },
        },
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "ChatKit resource not found."}


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("Synthetic store failure"),
        ValidationError.from_exception_data(
            "Synthetic store record",
            [{"type": "missing", "loc": ("created_at",), "input": {}}],
        ),
    ],
)
def test_process_request_redacts_unexpected_store_failure(monkeypatch, failure, caplog):
    async def fail_to_load_thread(
        thread_id: str, context: RequestContext
    ) -> ThreadMetadata:
        raise failure

    with make_server() as server, make_client(server) as client:
        monkeypatch.setattr(server.store, "load_thread", fail_to_load_thread)
        response = client.post(
            "/chatkit",
            json={
                "type": "threads.get_by_id",
                "params": {"thread_id": "example-thread"},
            },
        )

    assert response.status_code == 500
    assert "Reload" in response.json()["detail"]
    assert "Synthetic" not in response.text
    (record,) = [
        r for r in caplog.records if r.name == "turnspan" and r.levelname == "ERROR"
    ]
    assert vars(record)["turnspan_stage"] == "load_thread"
    assert vars(record)["turnspan_exception_type"] == type(failure).__name__
    assert record.exc_info is None


def test_unencodable_sync_reply_reports_operation_and_redacts_error(
    monkeypatch, caplog
):
    # A custom serializer can fail after the operation successfully returns.
    failure = RuntimeError("synthetic transcription content")

    def fail(_reply):
        raise failure

    monkeypatch.setattr("turnspan.fastapi.encode_message", fail)
    with (
        make_server(
            transcribe_callback=lambda *_: TranscriptionResult(text="done")
        ) as server,
        make_client(server) as client,
    ):
        response = client.post(
            "/chatkit",
            json={
                "type": "input.transcribe",
                "params": {"audio_base64": "YQ==", "mime_type": "audio/wav"},
            },
        )
    assert response.status_code == 500
    assert "Reload" in response.json()["detail"]
    assert str(failure) not in response.text
    (record,) = [
        r for r in caplog.records if r.name == "turnspan" and r.levelname == "ERROR"
    ]
    assert vars(record)["turnspan_stage"] == "encode_message"
    assert vars(record)["turnspan_exception_type"] == "RuntimeError"
    assert record.exc_info is None
    assert str(failure) not in caplog.text


async def test_unencodable_sse_reports_turn_and_closes_producer(monkeypatch, caplog):
    closed = False

    async def events():
        nonlocal closed
        try:
            yield ProgressUpdateEvent(text="synthetic progress")
        finally:
            closed = True

    def fail(_event):
        raise PydanticSerializationError("synthetic progress")

    monkeypatch.setattr("turnspan.fastapi.encode_sse", fail)
    result = StreamingResult(events(), turn_id="test-turn")
    response = ChatKitStreamingResponse(result)

    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(_message):
        pass

    with pytest.raises(PydanticSerializationError):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert closed
    (record,) = [
        r for r in caplog.records if r.name == "turnspan" and r.levelname == "ERROR"
    ]
    assert vars(record)["turnspan_stage"] == "encode_sse"
    assert vars(record)["turnspan_turn_id"] == "test-turn"
    assert vars(record)["turnspan_exception_type"] == "PydanticSerializationError"
    assert record.exc_info is None
    assert "synthetic progress" not in caplog.text


@pytest.mark.parametrize("valid", [False, True])
async def test_widget_action_validates_effect_before_yielding(valid: bool):
    payload = {"rows": [None, True, {"score": 1.5}]} if valid else {"rows": [object()]}

    async def show_effect(_turn):
        yield ClientEffectEvent.model_validate({"name": "highlight", "data": payload})

    thread = make_thread()
    with make_server() as fixture:
        store = fixture.store
        await seed_thread(store, thread, DEFAULT_CONTEXT)
        server = Server(
            Agent(name="unused"), store=store, stream_actions={"highlight": show_effect}
        )
        op = StreamWidgetAction(
            thread_id=thread.id, action=IncomingAction(type="highlight")
        )
        stream = await server.execute(op, DEFAULT_CONTEXT)
        assert isinstance(stream, StreamingResult) and stream.turn_id
        async with stream:
            events = [event async for event in stream]
        state = await store.load_turn_state(thread.id, stream.turn_id, DEFAULT_CONTEXT)
    effects = [event for event in events if isinstance(event, ClientEffectEvent)]
    if valid:
        (effect,) = effects
        assert json.loads(encode_message(effect))["data"] == payload
        assert state is TurnState.COMPLETED
    else:
        assert not effects
        assert any(isinstance(event, ErrorEvent) for event in events)
        assert state is TurnState.FAILED


def test_app_log_context_survives_redacted_http_failure(monkeypatch, caplog):
    original_factory = logging.getLogRecordFactory()

    def app_record(*args, **kwargs):
        record = original_factory(*args, **kwargs)
        vars(record).update(turn_id="app-turn", error_type="app-context")
        return record

    problem = RuntimeError("Synthetic database detail")

    async def fail(*args, **kwargs):
        raise problem

    with make_server() as server, make_client(server) as client:
        monkeypatch.setattr(server.store, "load_thread", fail)
        logging.setLogRecordFactory(app_record)
        try:
            response = client.post(
                "/chatkit",
                json={
                    "type": "threads.get_by_id",
                    "params": {"thread_id": "example"},
                },
            )
        finally:
            logging.setLogRecordFactory(original_factory)

    assert response.status_code == 500
    assert str(problem) not in response.text
    (record,) = [
        r for r in caplog.records if r.name == "turnspan" and r.levelname == "ERROR"
    ]
    fields = vars(record)
    assert (fields["turn_id"], fields["error_type"]) == ("app-turn", "app-context")
    assert fields["turnspan_turn_id"] is None
    assert fields["turnspan_request_id"] == response.headers["x-request-id"]
    assert fields["turnspan_request_id"] in response.json()["detail"]
    assert fields["turnspan_stage"] == "load_thread"
    assert fields["turnspan_exception_type"] == "RuntimeError"
    assert record.exc_info is None
    assert str(problem) not in caplog.text


def _create_thread_body():
    return {
        "type": "threads.create",
        "params": {
            "input": {
                "content": [{"type": "input_text", "text": "Hello"}],
                "attachments": [],
                "inference_options": {},
            },
        },
    }


@pytest.mark.parametrize(
    ("operation", "previous_error", "state"),
    [
        ("start_turn", False, TurnState.ACCEPTED),
        ("finish_turn", False, TurnState.RUNNING),
        ("finish_turn", True, TurnState.RUNNING),
    ],
)
async def test_unconfirmed_turn_reports_one_safe_sse_error(
    operation, previous_error, state, monkeypatch, caplog
):
    async def respond(_turn):
        if previous_error:
            yield ErrorEvent(message="Check your selection.", allow_retry=False)

    affected = []

    async def fail(thread_id, turn_id, *args, **kwargs):
        affected.append((thread_id, turn_id))
        raise OSError("private storage detail")

    with make_server(responder=respond) as server, make_client(server) as client:
        monkeypatch.setattr(server.store, operation, fail)
        response = client.post("/chatkit", json=_create_thread_body())
        ((thread_id, turn_id),) = affected
        assert (
            await server.store.load_turn_state(thread_id, turn_id, DEFAULT_CONTEXT)
            is state
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [decode_event(line) for line in response.content.splitlines() if line]
    (error,) = [e for e in events if isinstance(e, ErrorEvent)]
    assert not error.allow_retry and error.message
    if previous_error:
        assert error.message == "Check your selection."
    else:
        assert "Reload" in error.message
        assert response.headers["x-request-id"] in error.message
    assert "private storage detail" not in response.text + caplog.text
    (record,) = [
        r for r in caplog.records if r.name == "turnspan" and r.levelname == "ERROR"
    ]
    assert vars(record)["turnspan_stage"] == operation
    assert vars(record)["turnspan_turn_id"] == turn_id


@pytest.mark.parametrize("error", [asyncio.CancelledError(), ClientDisconnect()])
async def test_stream_recovery_does_not_translate_disconnects(error):
    async def events():
        yield ProgressUpdateEvent(text="Working")
        raise error

    result = StreamingResult(events())
    stream = ChatKitStreamingResponse(result).stream_events(result)
    async with result:
        assert isinstance(await anext(stream), ProgressUpdateEvent)
        with pytest.raises(type(error)) as raised:
            await anext(stream)
    assert raised.value is error


async def test_http_response_setup_failure_abandons_unopened_turn(monkeypatch, caplog):
    affected = []

    def fail(result, *, send_timeout_seconds):
        affected.append((result.thread_id, result.turn_id))
        raise RuntimeError("private setup detail")

    monkeypatch.setattr("turnspan.fastapi.ChatKitStreamingResponse", fail)
    with make_server() as server, make_client(server) as client:
        response = client.post("/chatkit", json=_create_thread_body())
        ((thread_id, turn_id),) = affected
        assert (
            await server.store.load_turn_state(thread_id, turn_id, DEFAULT_CONTEXT)
            is TurnState.ABANDONED
        )
    assert response.status_code == 500
    assert "private setup detail" not in response.text + caplog.text
    (record,) = [
        r for r in caplog.records if r.name == "turnspan" and r.levelname == "ERROR"
    ]
    assert vars(record)["turnspan_stage"] == "create_stream_response"
    assert vars(record)["turnspan_turn_id"] == turn_id


@pytest.mark.parametrize("error", [UnsupportedOperationError, InvalidOperationError])
@pytest.mark.parametrize("public", [False, True])
def test_visitor_text_requires_explicit_opt_in(monkeypatch, error, public):
    async def reject(*args, **kwargs):
        if public:
            raise error.public("Choose another file.")
        raise error("private input from callback")

    with make_server() as server, make_client(server) as client:
        monkeypatch.setattr(server.store, "load_thread", reject)
        response = client.post(
            "/chatkit",
            json={"type": "threads.get_by_id", "params": {"thread_id": "test"}},
        )
    assert response.status_code == 422
    assert "private" not in response.text
    assert ("Choose another file." in response.text) is public
    assert response.headers["x-request-id"]


@pytest.mark.parametrize("limit", [0, -1, True])
@pytest.mark.parametrize("operation", ["threads.list", "items.list"])
def test_page_size_rejected_before_storage(
    client: TestClient, operation: str, limit: int
):
    response = client.post(
        "/chatkit",
        json={"type": operation, "params": {"thread_id": "unknown", "limit": limit}},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["location"][-1] == "limit"


def test_negative_attachment_size_never_reaches_app(client: TestClient):
    response = client.post(
        "/chatkit",
        json={
            "type": "attachments.create",
            "params": {"size": -1, "name": "a", "mime_type": "image/png"},
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["location"][-1] == "size"


@pytest.mark.parametrize(("extra", "expected"), [(b"", 200), (b" ", 413)])
async def test_request_limit_checks_actual_chunks_and_preserves_diagnostics(
    monkeypatch,
    extra: bytes,
    expected: int,
):
    import turnspan.fastapi as adapter

    outcomes = []
    payload = b'{"type":"threads.list","params":{"limit":100}}'
    monkeypatch.setattr(adapter, "_MAX_REQUEST_BYTES", len(payload))
    with make_server() as server:
        server._on_request_finished = outcomes.append
        chunks = iter([payload[:12], payload[12:] + extra])

        async def read():
            if (chunk := next(chunks, None)) is not None:
                return {"type": "http.request", "body": chunk, "more_body": True}
            assert not extra, "stop consuming the stream at the limit"
            return {"type": "http.request", "body": b"", "more_body": False}

        request = Request(
            {"type": "http", "headers": [(b"content-length", b"1")]}, receive=read
        )
        response = await process_request(server, request, DEFAULT_CONTEXT)
        assert response.status_code == expected
        assert outcomes[-1].request_id == response.headers["X-Request-ID"]
        assert outcomes[-1].http_status == expected


async def test_chatkit_history_limit_returns_a_bounded_page_and_next_cursor():
    with make_server() as server:
        for number in range(105):
            await seed_thread(
                server.store, make_thread(f"thread-{number}"), DEFAULT_CONTEXT
            )
        with make_client(server) as web:

            def page(after=None):
                response = web.post(
                    "/chatkit",
                    json={
                        "type": "threads.list",
                        "params": {"order": "desc", "limit": 9999, "after": after},
                    },
                )
                assert response.status_code == 200
                return response.json()

            first = page()
            assert first["has_more"] and len(first["data"]) == 100
            second = page(first["after"])
            assert not second["has_more"] and len(second["data"]) == 5
            assert {thread["id"] for thread in first["data"] + second["data"]} == {
                f"thread-{n}" for n in range(105)
            }


async def test_read_request_caps_before_server_construction():
    from starlette.exceptions import HTTPException

    from turnspan.fastapi import read_request

    async def receive():
        return {"type": "http.request", "body": b"abc", "more_body": False}

    for invalid in (0, -1, 34_000_001):
        with pytest.raises(ValueError):
            await read_request(
                Request({"type": "http"}, receive=receive), max_bytes=invalid
            )
    with pytest.raises(HTTPException) as refused:
        await read_request(Request({"type": "http"}, receive=receive), max_bytes=2)
    assert refused.value.status_code == 413
