"""Exercise an installed SDK with a signed FastAPI route and a temporary SQLite store."""

import asyncio
import hmac
import json
import secrets
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx2
from agents import Agent, RunConfig
from agents.testing import ModelCall, ModelStep, assistant_message
from fastapi import FastAPI, HTTPException, Request

from docs.examples.demo_app import create_example_app
from docs.examples.demo_model import DemoModel, latest_question
from docs.examples.loopback_server import serve_loopback
from turnspan.agents import AgentContext
from turnspan.server import Server
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ThreadStore
from turnspan.turns import (
    RunAgent,
    TextReply,
    Turn,
    TurnOutcome,
    TurnState,
    UserMessageTurn,
    WidgetActionTurn,
)


@dataclass(frozen=True)
class TestVisitor:
    user_id: str


class SmokeApp:
    def __init__(self, store: ThreadStore[TestVisitor]) -> None:
        self.store = store
        self.paused = asyncio.Event()
        self.paused_reply_closed = asyncio.Event()
        self.release_pause = asyncio.Event()
        self.finished_turns: asyncio.Queue[tuple[Turn[TestVisitor], TurnOutcome]] = (
            asyncio.Queue()
        )
        self.server = Server(
            Agent[AgentContext[TestVisitor]](
                name="Transport check", model=DemoModel(self.reply, self.chunks)
            ),
            store=store,
            run_config=RunConfig(tracing_disabled=True),
            stream_actions={
                "pause": self.action,
                "continue": self.action,
                "ask": self.ask,
            },
            on_turn_finished=self.on_turn_finished,
        )

    def reply(self, call: ModelCall) -> ModelStep:
        text = {
            "pause": "Partial reply.",
            "Summarize.": "Synthetic summary.",
        }.get(latest_question(call), "Synthetic reply.")
        return ModelStep(output=[assistant_message(text)])

    async def chunks(self, text: str) -> AsyncGenerator[str]:
        yield text
        if text == "Partial reply.":
            self.paused.set()
            try:
                await self.release_pause.wait()
            finally:
                self.paused_reply_closed.set()

    async def action(self, turn: Turn[TestVisitor]) -> AsyncIterator[TextReply]:
        assert isinstance(turn.input, WidgetActionTurn)
        if turn.input.action.type == "pause":
            yield TextReply(self.chunks("Partial reply."))
        else:
            yield TextReply("Synthetic widget action.")

    async def ask(self, turn: Turn[TestVisitor]) -> RunAgent:
        return RunAgent("Summarize.", before=(TextReply("Preparing summary."),))

    async def on_turn_finished(
        self, turn: Turn[TestVisitor], outcome: TurnOutcome
    ) -> None:
        self.finished_turns.put_nowait((turn, outcome))


def create_app(
    store_factory: Callable[[], ThreadStore[TestVisitor]], signing_key: bytes
) -> FastAPI:
    """Create a test app that constructs its store on the first authenticated request."""

    @cache
    def get_server() -> Server[TestVisitor]:
        server = SmokeApp(store_factory())
        app.state.smoke_server = server
        return server.server

    def signature(visitor_id: str) -> bytes:
        return hmac.digest(signing_key, visitor_id.encode(), "sha256").hex().encode()

    def identify_visitor(request: Request) -> TestVisitor:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        visitor_id, _, supplied = token.partition(".")
        if (
            scheme.lower() != "bearer"
            or not visitor_id
            or not hmac.compare_digest(supplied.encode(), signature(visitor_id))
        ):
            raise HTTPException(401, "Invalid test visitor session.")
        return TestVisitor(visitor_id)

    app = create_example_app(lambda _: get_server(), identify_visitor)

    @app.post("/session")
    async def session() -> dict[str, str]:
        visitor_id = uuid4().hex
        return {"token": f"{visitor_id}.{signature(visitor_id).decode()}"}

    return app


async def run_smoke(db_path: Path) -> None:
    app = create_app(
        lambda: SQLiteThreadStore[TestVisitor](db_path), secrets.token_bytes(32)
    )

    async with serve_loopback(app) as url:
        try:
            async with (
                asyncio.timeout(10),
                httpx2.AsyncClient(base_url=url, timeout=5, trust_env=False) as client,
            ):
                await _check_signed_requests(client, app)
        finally:
            # Let an interrupted check drain its fixture before the database is removed.
            smoke_server: SmokeApp | None = getattr(app.state, "smoke_server", None)
            if smoke_server is not None:
                smoke_server.release_pause.set()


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
    assert response.headers["cache-control"] == "no-store"
    assert "x-accel-buffering" not in response.headers
    server: SmokeApp = app.state.smoke_server

    async def disconnect_after_partial(payload: dict[str, object]) -> str | None:
        server.paused.clear()
        server.paused_reply_closed.clear()
        thread_id = None
        async with client.stream(
            "POST",
            "/chatkit",
            json=payload,
            headers={"Authorization": f"Bearer {owner}"},
        ) as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            assert stream.headers["cache-control"] == "no-store"
            assert stream.headers["x-accel-buffering"] == "no"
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
                    elif (
                        event["type"] == "thread.item.updated"
                        and event["update"].get("delta") == "Partial reply."
                    ):
                        break
                else:
                    raise AssertionError(
                        "The HTTP stream ended before the partial reply."
                    )
                await server.paused.wait()
                assert not server.paused_reply_closed.is_set()
                assert server.finished_turns.empty()
            finally:
                if isinstance(lines, AsyncGenerator):
                    await lines.aclose()
        return thread_id

    thread_id = await disconnect_after_partial({
        "type": "threads.create",
        "params": {"input": user_message("pause")},
    })
    assert thread_id is not None
    first_turn, outcome = await server.finished_turns.get()
    assert isinstance(first_turn.input, UserMessageTurn)
    assert outcome is TurnOutcome.CANCELLED and server.paused_reply_closed.is_set()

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
    _, outcome = await server.finished_turns.get()
    assert outcome is TurnOutcome.COMPLETED
    response = await post(reload_thread, token=owner)
    assert response.status_code == 200 and b"Synthetic reply." in response.content

    def widget_action(name: str) -> dict[str, object]:
        return {
            "type": "threads.custom_action",
            "params": {"thread_id": thread_id, "action": {"type": name}},
        }

    await disconnect_after_partial(widget_action("pause"))
    action_turn, outcome = await server.finished_turns.get()
    assert isinstance(action_turn.input, WidgetActionTurn)
    assert action_turn.input.action.type == "pause"
    assert outcome is TurnOutcome.CANCELLED and server.paused_reply_closed.is_set()
    state = await server.store.load_turn_state(
        thread_id, action_turn.id, action_turn.context
    )
    assert state is TurnState.CANCELLED

    response = await post(widget_action("continue"), token=owner)
    assert (
        response.status_code == 200 and b"Synthetic widget action." in response.content
    )
    action_turn, outcome = await server.finished_turns.get()
    assert isinstance(action_turn.input, WidgetActionTurn)
    assert outcome is TurnOutcome.COMPLETED

    response = await post(widget_action("ask"), token=owner)
    assert response.status_code == 200
    updates = response.content
    assert updates.index(b"Preparing summary.") < updates.index(b"Synthetic summary.")
    action_turn, outcome = await server.finished_turns.get()
    assert isinstance(action_turn.input, WidgetActionTurn)
    assert outcome is TurnOutcome.COMPLETED
    response = await post(reload_thread, token=owner)
    assert (
        b"Synthetic summary." in response.content
        and b"Summarize." not in response.content
    )


def main() -> None:
    with TemporaryDirectory() as tmp:
        asyncio.run(run_smoke(Path(tmp) / "smoke.sqlite3"))
    print(
        "Signed ChatKit smoke passed over Uvicorn with messages, widget actions, "
        "disconnect cleanup, reload, and owner isolation."
    )


if __name__ == "__main__":
    main()
