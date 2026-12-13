"""A real ChatKit server that records turn outcomes against SQLite."""

from collections.abc import AsyncIterator, Callable
from pathlib import Path

from agents import Agent

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore
from tests.helpers.server import DEFAULT_CONTEXT, EventServer
from turnspan.events import (
    ThreadStreamEvent,
)
from turnspan.models import (
    InferenceOptions,
    ThreadItem,
    UserMessageInput,
    UserMessageTextContent,
)
from turnspan.requests import (
    StreamingReq,
    ThreadCreateParams,
    ThreadsCreateReq,
)
from turnspan.server import StreamingResult
from turnspan.turns import (
    Turn,
    TurnOutcome,
    _RunEvent,
)


class RecordingServer(EventServer[RequestContext]):
    def __init__(
        self,
        path: Path,
        responder: Callable[[Turn[RequestContext]], AsyncIterator[_RunEvent]],
        *,
        stream_action_names: tuple[str, ...] = (),
        agent: Agent | None = None,
    ):
        super().__init__(
            SQLiteStore(str(path / "turns.sqlite")),
            agent=agent,
            on_turn_finished=self.on_turn_finished,
            stream_actions={name: self._run_agent for name in stream_action_names},
        )
        self.responder = responder
        self.received: list[Turn[RequestContext]] = []
        self.finished: list[
            tuple[Turn[RequestContext], TurnOutcome, list[ThreadItem]]
        ] = []

    def _run_agent(self, turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        self.received.append(turn)
        return self.responder(turn)

    async def on_turn_finished(
        self, turn: Turn[RequestContext], outcome: TurnOutcome
    ) -> None:
        items = await self.store.load_thread_items(
            turn.thread.id, None, 20, "asc", turn.context
        )
        self.finished.append((turn, outcome, items.data))

    async def open_stream(self, request: StreamingReq) -> StreamingResult:
        stream = await self.process(request, DEFAULT_CONTEXT)
        assert isinstance(stream, StreamingResult)
        return stream

    async def consume(self, request: StreamingReq) -> list[ThreadStreamEvent]:
        return [event async for event in await self.open_stream(request)]


def create_thread() -> ThreadsCreateReq:
    return ThreadsCreateReq(
        params=ThreadCreateParams(
            input=UserMessageInput(
                content=[UserMessageTextContent(text="Hello")],
                attachments=[],
                inference_options=InferenceOptions(),
            )
        )
    )
