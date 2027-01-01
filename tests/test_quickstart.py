import json

import httpx2
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter

from docs.examples import model_quickstart, quickstart
from tests.helpers.provider import mock_client, responses_stream
from tests.helpers.server import decode_event
from turnspan.errors import InvalidRequestError
from turnspan.events import (
    AssistantMessageContentPartTextDelta,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
)
from turnspan.models import AssistantMessageItem
from turnspan.protocol import parse_request
from turnspan.requests import ChatKitReq


def _message(text: str) -> dict:
    return {
        "content": [{"type": "input_text", "text": text}],
        "attachments": [],
        "inference_options": {},
    }


def _events(body: bytes) -> list[ThreadStreamEvent]:
    return [
        decode_event(line) for line in body.splitlines() if line.startswith(b"data: ")
    ]


def test_demo_request_schema_matches_the_chatkit_parser(tmp_path):
    path = tmp_path / "schema.db"
    with TestClient(quickstart.create_app(database=path)) as client:
        operation = client.get("/openapi.json").json()["paths"]["/chatkit"]["post"]
    body = operation["requestBody"]["content"]["application/json"]
    schema = body["schema"]
    Draft202012Validator.check_schema(schema)
    assert "$ref" not in json.dumps(schema)
    branches = {
        variant["properties"]["type"]["const"]: variant for variant in schema["oneOf"]
    }
    accepted = TypeAdapter(ChatKitReq).json_schema()["discriminator"]["mapping"]
    assert len(branches) == len(schema["oneOf"]) == len(accepted)
    assert branches.keys() == accepted.keys()
    assert branches["threads.create"]["title"] == "threads.create (event stream)"
    assert branches["threads.list"]["title"] == "threads.list (JSON reply)"
    validator = Draft202012Validator(schema)
    for example in (
        body["example"],
        {"type": "threads.create", "params": {"input": _message("Hello")}},
        {
            "type": "attachments.create",
            "params": {"name": "x", "mime_type": "text/plain", "size": 0},
        },
    ):
        validator.validate(example)
        parse_request(json.dumps(example))

    missing_tag = _message("Hello")
    del missing_tag["content"][0]["type"]
    for invalid in (
        {"params": {}},
        {"type": "threads.list"},
        {"type": "threads.list", "params": {"limit": 0}},
        {"type": "threads.create", "params": {}},
        {"type": "threads.create", "params": {"input": missing_tag}},
        {
            "type": "attachments.create",
            "params": {"name": "x", "mime_type": "text/plain", "size": -1},
        },
        {
            "type": "threads.add_client_tool_output",
            "params": {"thread_id": "t", "result": {}},
        },
    ):
        assert not validator.is_valid(invalid)
        with pytest.raises(InvalidRequestError):
            parse_request(json.dumps(invalid))


def test_demo_documents_real_responses_without_opening_a_store(tmp_path):
    path = tmp_path / "demo.db"
    with TestClient(quickstart.create_app(database=path)) as client:
        operation = client.get("/openapi.json").json()["paths"]["/chatkit"]["post"]
        assert not path.exists()
        body = operation["requestBody"]["content"]["application/json"]
        responses = operation["responses"]
        assert set(responses["200"]["content"]) == {
            "application/json",
            "text/event-stream",
        }
        for status in ("400", "404", "409", "413", "422", "500"):
            assert set(responses[status]["content"]) == {"application/json"}
        for response in responses.values():
            assert "X-Request-ID" in response["headers"]
        result = client.post("/chatkit", json=body["example"])
        assert result.status_code == 200
        assert result.json()["data"] == []


def test_demo_parse_errors_keep_the_request_id_before_opening_a_store(
    monkeypatch, tmp_path
):
    path = tmp_path / "demo.db"
    monkeypatch.setattr("turnspan.fastapi._MAX_REQUEST_BYTES", 2)
    with TestClient(quickstart.create_app(database=path)) as client:
        ids = set()
        for payload, status in ((b"{", 400), (b"{}", 422), (b"{} ", 413)):
            result = client.post("/chatkit", content=payload)
            assert result.status_code == status
            assert result.headers["cache-control"] == "no-store"
            assert "x-accel-buffering" not in result.headers
            ids.add(result.headers["x-request-id"])
        assert len(ids) == 3
        assert not path.exists()


def test_demo_head_checks_the_page_without_starting_a_turn(tmp_path):
    path = tmp_path / "demo.db"
    with TestClient(quickstart.create_app(database=path)) as client:
        page = client.head("/")
        assert page.status_code == 200
        assert not page.content
        assert (
            page.headers["content-length"] == client.get("/").headers["content-length"]
        )
        assert client.head("/chatkit").status_code == 405
        assert not path.exists()


def test_quickstart_runs_two_turns_and_reloads_without_attachment_storage(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with TestClient(
        quickstart.create_app(database=tmp_path / "chatkit-demo.db")
    ) as client:
        attachment = client.post(
            "/chatkit",
            json={
                "type": "attachments.create",
                "params": {"name": "example.txt", "size": 7, "mime_type": "text/plain"},
            },
        )
        assert attachment.status_code == 422
        assert attachment.json()["detail"] == "Attachments are unavailable."

        first = client.post(
            "/chatkit",
            json={"type": "threads.create", "params": {"input": _message("Hi")}},
        )
        assert first.status_code == 200
        assert first.headers["content-type"].startswith("text/event-stream")
        first_events = _events(first.content)
        thread = next(
            e.thread for e in first_events if isinstance(e, ThreadCreatedEvent)
        )
        first_reply = first_events[-1]
        assert isinstance(first_reply, ThreadItemDoneEvent)
        assert first_reply.item.type == "assistant_message"

        follow_up = client.post(
            "/chatkit",
            json={
                "type": "threads.add_user_message",
                "params": {"thread_id": thread.id, "input": _message("Again")},
            },
        )
        assert follow_up.status_code == 200
        second_events = _events(follow_up.content)
        second_reply = second_events[-1]
        assert isinstance(second_reply, ThreadItemDoneEvent)
        assert second_reply.item.type == "assistant_message"
        assert second_reply.item.id != first_reply.item.id

        reloaded = client.post(
            "/chatkit",
            json={"type": "threads.get_by_id", "params": {"thread_id": thread.id}},
        )
        assert reloaded.status_code == 200
        items = reloaded.json()["items"]["data"]
        assert [item["type"] for item in items] == [
            "user_message",
            "assistant_message",
            "user_message",
            "assistant_message",
        ]
        assert [items[1]["id"], items[3]["id"]] == [
            first_reply.item.id,
            second_reply.item.id,
        ]
        assert items[3]["content"][0]["text"] == "Hello, world!"


def test_quickstart_serves_the_official_client_and_saves_widget_actions(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with TestClient(
        quickstart.create_app(database=tmp_path / "chatkit-demo.db")
    ) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert "<openai-chatkit>" in page.text
        assert "<code>widget</code>" in page.text
        assert "<code>slow</code>" in page.text
        assert "from the configured OpenAI model" not in page.text
        assert 'new URL("/chatkit", window.location.href)' in page.text
        assert (
            "https://cdn.platform.openai.com/deployments/chatkit/chatkit.js"
            in page.text
        )

        streamed = client.post(
            "/chatkit",
            json={"type": "threads.create", "params": {"input": _message("widget")}},
        )
        assert streamed.status_code == 200
        events = _events(streamed.content)
        created, widget = events[0], events[-1]
        assert isinstance(created, ThreadCreatedEvent)
        assert isinstance(widget, ThreadItemDoneEvent)
        assert widget.item.type == "widget"
        action = widget.item.widget.model_dump()["children"][1]["onClickAction"]
        response = client.post(
            "/chatkit",
            json={
                "type": "threads.custom_action",
                "params": {
                    "thread_id": created.thread.id,
                    "item_id": widget.item.id,
                    "action": action,
                },
            },
        )
        assert response.status_code == 200
        updated = _events(response.content)[-1]
        assert isinstance(updated, ThreadItemReplacedEvent)
        assert updated.item.id == widget.item.id

        reloaded = client.post(
            "/chatkit",
            json={
                "type": "threads.get_by_id",
                "params": {"thread_id": created.thread.id},
            },
        )
        assert reloaded.status_code == 200
        assert reloaded.json()["items"]["data"][-1]["widget"]["children"] == [
            {"type": "Text", "value": "Widget state saved."}
        ]


def test_quickstart_slow_reply_streams_text_before_finishing(monkeypatch, tmp_path):
    monkeypatch.setattr(quickstart, "_SLOW_STEP_SECONDS", 0)
    with TestClient(
        quickstart.create_app(database=tmp_path / "chatkit-demo.db")
    ) as client:
        response = client.post(
            "/chatkit",
            json={"type": "threads.create", "params": {"input": _message("slow")}},
        )
        assert response.status_code == 200

    events = _events(response.content)
    chunks = [
        event.update.delta
        for event in events
        if isinstance(event, ThreadItemUpdatedEvent)
        and isinstance(event.update, AssistantMessageContentPartTextDelta)
    ]
    assert chunks[0] == "The demo is streaming."
    assert len(chunks) > 1
    reply = events[-1]
    assert isinstance(reply, ThreadItemDoneEvent)
    assert isinstance(reply.item, AssistantMessageItem)
    assert reply.item.content[0].text == "".join(chunks)


@pytest.mark.parametrize(
    ("setting", "override", "expected"),
    [
        (None, None, "gpt-6.2-sol"),
        ("gpt-6.1-terra", None, "gpt-6.1-terra"),
        ("gpt-6.3-astra", None, "gpt-6.3-astra"),
        ("gpt-6.3-astra", "gpt-6-luna", "gpt-6-luna"),
    ],
)
async def test_model_quickstart_streams_and_reuses_saved_history(
    monkeypatch, tmp_path, setting, override, expected
):
    if setting is None:
        monkeypatch.delenv("TURNSPAN_DEMO_MODEL", raising=False)
    else:
        monkeypatch.setenv("TURNSPAN_DEMO_MODEL", setting)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    database = tmp_path / "model.db"
    model_requests = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/responses"
        model_requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=responses_stream(len(model_requests), model=expected),
        )

    async with mock_client(respond) as provider:
        model_app = model_quickstart.create_app(
            client=provider, database=database, model=override
        )
        async with (
            model_app.router.lifespan_context(model_app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=model_app), base_url="http://test"
            ) as client,
        ):
            page = await client.get("/")
            assert page.status_code == 200
            assert page.headers["content-type"].startswith("text/html")
            assert "<openai-chatkit>" in page.text
            assert "from the configured OpenAI model" in page.text
            assert "<code>widget</code>" not in page.text
            assert "<code>slow</code>" not in page.text
            assert not model_requests

            first = await client.post(
                "/chatkit",
                json={
                    "type": "threads.create",
                    "params": {"input": _message("First request")},
                },
            )
            assert first.status_code == 200
            assert first.headers["content-type"].startswith("text/event-stream")
            first_events = _events(first.content)
            thread = next(
                event.thread
                for event in first_events
                if isinstance(event, ThreadCreatedEvent)
            )
            assert any(
                isinstance(event, ThreadItemUpdatedEvent)
                and isinstance(event.update, AssistantMessageContentPartTextDelta)
                and event.update.delta == "Example reply"
                for event in first_events
            )
        restarted_app = model_quickstart.create_app(
            client=provider, database=database, model=override
        )
        async with (
            restarted_app.router.lifespan_context(restarted_app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=restarted_app),
                base_url="http://test",
            ) as client,
        ):
            # The demo routes using server configuration even if a browser
            # submits its own model selection after a restart.
            follow_up = _message("Follow-up")
            follow_up["inference_options"]["model"] = "browser-selection"
            second = await client.post(
                "/chatkit",
                json={
                    "type": "threads.add_user_message",
                    "params": {"thread_id": thread.id, "input": follow_up},
                },
            )
            assert second.status_code == 200
            reply = _events(second.content)[-1]
            assert isinstance(reply, ThreadItemDoneEvent)
            assert isinstance(reply.item, AssistantMessageItem)
            assert reply.item.content[0].text == "Example reply"

    assert len(model_requests) == 2
    assert all(request["model"] == expected for request in model_requests)
    assert model_requests[0]["stream"] is True
    history = model_requests[1]["input"]
    assert [item["role"] for item in history] == ["user", "assistant", "user"]
    assert "First request" in json.dumps(history[0])
    assert "Example reply" in json.dumps(history[1])
    assert "Follow-up" in json.dumps(history[2])
