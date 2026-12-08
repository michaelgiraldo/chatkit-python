"""Exercise an installed SDK with a signed FastAPI route and a temporary SQLite store."""

import asyncio
import hmac
import json
import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from starlette.types import Message

from chatkit.errors import InvalidRequestError
from chatkit.events import (
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadStreamEvent,
)
from chatkit.fastapi import invalid_request_response, process_operation
from chatkit.models import (
    AssistantMessageContent,
    AssistantMessageItem,
    UserMessageTextContent,
)
from chatkit.protocol import parse_request
from chatkit.server import ChatKitServer
from chatkit.store import ThreadStore
from chatkit.turns import Turn, UserMessageTurn
from docs.examples.sqlite_thread_store import SQLiteThreadStore


@dataclass(frozen=True)
class TestVisitor:
    user_id: str


class SmokeServer(ChatKitServer[TestVisitor]):
    async def respond(
        self, turn: Turn[TestVisitor]
    ) -> AsyncIterator[ThreadStreamEvent]:
        pause = isinstance(turn.input, UserMessageTurn) and any(
            isinstance(part, UserMessageTextContent) and part.text == "pause"
            for part in turn.input.message.content
        )
        item = AssistantMessageItem(
            id=self.store.generate_item_id("message", turn.thread, turn.context),
            thread_id=turn.thread.id,
            created_at=datetime.now(UTC),
            content=[
                AssistantMessageContent(
                    text="Partial reply." if pause else "Synthetic reply."
                )
            ],
        )
        if pause:
            yield ThreadItemAddedEvent(item=item)
            await asyncio.Future()
        yield ThreadItemDoneEvent(item=item)


def create_app(
    store_factory: Callable[[], ThreadStore[TestVisitor]], signing_key: bytes
) -> FastAPI:
    """Create a test app that constructs its store on the first authenticated request."""
    app = FastAPI()

    @cache
    def get_server() -> SmokeServer:
        return SmokeServer(store_factory())

    def signature(visitor_id: str) -> bytes:
        return hmac.digest(signing_key, visitor_id.encode(), "sha256").hex().encode()

    @app.post("/session")
    async def session() -> dict[str, str]:
        visitor_id = uuid4().hex
        return {"token": f"{visitor_id}.{signature(visitor_id).decode()}"}

    @app.post("/chatkit")
    async def chatkit(request: Request) -> Response:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        visitor_id, _, supplied = token.partition(".")
        if (
            scheme.lower() != "bearer"
            or not visitor_id
            or not hmac.compare_digest(supplied.encode(), signature(visitor_id))
        ):
            raise HTTPException(401, "Invalid test visitor session.")
        try:
            operation = parse_request(await request.body())
        except InvalidRequestError as error:
            return invalid_request_response(error)
        return await process_operation(get_server(), operation, TestVisitor(visitor_id))

    return app


async def run_smoke(db_path: Path) -> None:
    app = create_app(
        lambda: SQLiteThreadStore[TestVisitor](db_path), secrets.token_bytes(32)
    )

    async def post(
        path: str,
        payload: dict[str, object],
        *,
        token: str = "",
        disconnect_on: bytes | None = None,
    ) -> tuple[int, bytes]:
        incoming: asyncio.Queue[Message] = asyncio.Queue()
        incoming.put_nowait({
            "type": "http.request",
            "body": json.dumps(payload).encode(),
        })
        status = 0
        body = bytearray()

        async def send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                body.extend(chunk)
                if disconnect_on is not None and disconnect_on in chunk:
                    incoming.put_nowait({"type": "http.disconnect"})

        async with asyncio.timeout(5):
            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                    "method": "POST",
                    "path": path,
                    "query_string": b"",
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"authorization", f"Bearer {token}".encode()),
                    ],
                },
                incoming.get,
                send,
            )
        return status, bytes(body)

    def user_message(text: str) -> dict[str, object]:
        return {
            "content": [{"type": "input_text", "text": text}],
            "attachments": [],
            "inference_options": {},
        }

    async def new_visitor() -> str:
        status, body = await post("/session", {})
        assert status == 200
        return json.loads(body)["token"]

    owner = await new_visitor()
    other = await new_visitor()
    listing = {"type": "threads.list", "params": {}}
    status, _ = await post("/chatkit", listing, token=owner + "forged")
    assert status == 401
    status, _ = await post("/chatkit", {"type": "invalid"}, token=owner)
    assert status == 422
    status, body = await post("/chatkit", listing, token=owner)
    assert status == 200 and not json.loads(body)["data"]

    status, body = await post(
        "/chatkit",
        {"type": "threads.create", "params": {"input": user_message("pause")}},
        token=owner,
        disconnect_on=b"Partial reply.",
    )
    assert status == 200 and b"Partial reply." in body
    events = [
        json.loads(line[6:]) for line in body.splitlines() if line.startswith(b"data: ")
    ]
    assert not any(
        event["type"] == "thread.item.done"
        and event["item"]["type"] == "assistant_message"
        for event in events
    )
    (thread_id,) = [
        event["thread"]["id"] for event in events if event["type"] == "thread.created"
    ]

    status, body = await post("/chatkit", listing, token=owner)
    assert status == 200
    assert [thread["id"] for thread in json.loads(body)["data"]] == [thread_id]
    status, body = await post("/chatkit", listing, token=other)
    assert status == 200 and not json.loads(body)["data"]

    reload_thread = {"type": "threads.get_by_id", "params": {"thread_id": thread_id}}
    status, body = await post("/chatkit", reload_thread, token=owner)
    assert status == 200 and b"Partial reply." in body
    status, _ = await post("/chatkit", reload_thread, token=other)
    assert status == 404

    status, body = await post(
        "/chatkit",
        {
            "type": "threads.add_user_message",
            "params": {"thread_id": thread_id, "input": user_message("continue")},
        },
        token=owner,
    )
    assert status == 200 and b"Synthetic reply." in body
    status, body = await post("/chatkit", reload_thread, token=owner)
    assert status == 200 and b"Synthetic reply." in body


def main() -> None:
    with TemporaryDirectory() as tmp:
        asyncio.run(run_smoke(Path(tmp) / "smoke.sqlite3"))
    print(
        "Signed ChatKit smoke passed: list, stream, disconnect, reload, and owner isolation."
    )


if __name__ == "__main__":
    main()
