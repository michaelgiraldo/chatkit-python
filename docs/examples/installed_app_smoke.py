"""Exercise an installed SDK with a signed FastAPI route and a temporary SQLite store."""

import asyncio
import hmac
import json
import secrets
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx2
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response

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
from chatkit.turns import Turn, TurnOutcome, UserMessageTurn
from docs.examples.sqlite_thread_store import SQLiteThreadStore


@dataclass(frozen=True)
class TestVisitor:
    user_id: str


class SmokeServer(ChatKitServer[TestVisitor]):
    def __init__(self, store: ThreadStore[TestVisitor]) -> None:
        super().__init__(store)
        self.paused = asyncio.Event()
        self.paused_reply_closed = asyncio.Event()
        self.release_pause = asyncio.Event()
        self.finished_turns: asyncio.Queue[TurnOutcome] = asyncio.Queue()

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
            self.paused.set()
            try:
                await self.release_pause.wait()
            finally:
                self.paused_reply_closed.set()
            return
        yield ThreadItemDoneEvent(item=item)

    async def on_turn_finished(
        self, turn: Turn[TestVisitor], outcome: TurnOutcome
    ) -> None:
        self.finished_turns.put_nowait(outcome)


def create_app(
    store_factory: Callable[[], ThreadStore[TestVisitor]], signing_key: bytes
) -> FastAPI:
    """Create a test app that constructs its store on the first authenticated request."""
    app = FastAPI()

    @cache
    def get_server() -> SmokeServer:
        server = SmokeServer(store_factory())
        app.state.smoke_server = server
        return server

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


class _LoopbackServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None]:
        # The smoke runner owns the process signal handlers.
        yield


async def run_smoke(db_path: Path) -> None:
    app = create_app(
        lambda: SQLiteThreadStore[TestVisitor](db_path), secrets.token_bytes(32)
    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        server = _LoopbackServer(
            uvicorn.Config(
                app,
                access_log=False,
                http="h11",
                lifespan="off",
                ws="none",
                proxy_headers=False,
                log_config=None,
                timeout_graceful_shutdown=2,
            )
        )
        async with asyncio.TaskGroup() as tasks:
            serving = tasks.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if serving.done():
                            raise RuntimeError(
                                "The loopback smoke server did not start."
                            )
                        await asyncio.sleep(0.01)
                async with (
                    asyncio.timeout(10),
                    httpx2.AsyncClient(
                        base_url=f"http://{host}:{port}", timeout=5, trust_env=False
                    ) as client,
                ):
                    await _check_signed_requests(client, app)
            finally:
                # Let an interrupted check drain its fixture before the database is removed.
                smoke_server: SmokeServer | None = getattr(
                    app.state, "smoke_server", None
                )
                if smoke_server is not None:
                    smoke_server.release_pause.set()
                server.should_exit = True
                async with asyncio.timeout(5):
                    await asyncio.shield(serving)


async def _check_signed_requests(client: httpx2.AsyncClient, app: FastAPI) -> None:
    async def post(
        payload: dict[str, object],
        *,
        token: str,
    ) -> httpx2.Response:
        return await client.post(
            "/chatkit", json=payload, headers={"Authorization": f"Bearer {token}"}
        )

    def user_message(text: str) -> dict[str, object]:
        return {
            "content": [{"type": "input_text", "text": text}],
            "attachments": [],
            "inference_options": {},
        }

    async def new_visitor() -> str:
        response = await client.post("/session")
        assert response.status_code == 200
        return response.json()["token"]

    owner = await new_visitor()
    other = await new_visitor()
    listing = {"type": "threads.list", "params": {}}
    response = await post(listing, token=owner + "forged")
    assert response.status_code == 401
    response = await post({"type": "invalid"}, token=owner)
    assert response.status_code == 422
    response = await post(listing, token=owner)
    assert response.status_code == 200 and not response.json()["data"]
    server: SmokeServer = app.state.smoke_server

    async with client.stream(
        "POST",
        "/chatkit",
        json={"type": "threads.create", "params": {"input": user_message("pause")}},
        headers={"Authorization": f"Bearer {owner}"},
    ) as stream:
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        thread_id = None
        lines = stream.aiter_lines()
        try:
            async for line in lines:
                if not line.startswith("data: "):
                    continue
                event = json.loads(line.removeprefix("data: "))
                if event["type"] == "thread.created":
                    thread_id = event["thread"]["id"]
                elif event["type"] == "thread.item.done":
                    assert event["item"]["type"] != "assistant_message"
                elif event["type"] == "thread.item.added":
                    assert event["item"]["content"][0]["text"] == "Partial reply."
                    break
            else:
                raise AssertionError("The HTTP stream ended before the partial reply.")
            assert thread_id is not None
            await server.paused.wait()
            assert not server.paused_reply_closed.is_set()
            assert server.finished_turns.empty()
        finally:
            if isinstance(lines, AsyncGenerator):
                await lines.aclose()
    assert await server.finished_turns.get() is TurnOutcome.CANCELLED
    assert server.paused_reply_closed.is_set()

    response = await post(listing, token=owner)
    assert response.status_code == 200
    assert [thread["id"] for thread in response.json()["data"]] == [thread_id]
    response = await post(listing, token=other)
    assert response.status_code == 200 and not response.json()["data"]

    reload_thread = {"type": "threads.get_by_id", "params": {"thread_id": thread_id}}
    response = await post(reload_thread, token=owner)
    assert response.status_code == 200 and b"Partial reply." in response.content
    response = await post(reload_thread, token=other)
    assert response.status_code == 404

    response = await post(
        {
            "type": "threads.add_user_message",
            "params": {"thread_id": thread_id, "input": user_message("continue")},
        },
        token=owner,
    )
    assert response.status_code == 200 and b"Synthetic reply." in response.content
    assert await server.finished_turns.get() is TurnOutcome.COMPLETED
    response = await post(reload_thread, token=owner)
    assert response.status_code == 200 and b"Synthetic reply." in response.content


def main() -> None:
    with TemporaryDirectory() as tmp:
        asyncio.run(run_smoke(Path(tmp) / "smoke.sqlite3"))
    print(
        "Signed ChatKit smoke passed over Uvicorn with streaming, disconnect cleanup, "
        "reload, and owner isolation."
    )


if __name__ == "__main__":
    main()
