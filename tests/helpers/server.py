import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import contextmanager
from typing import Any

from agents import Agent
from pydantic import TypeAdapter

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore
from turnspan.actions import Action
from turnspan.attachments import AttachmentService
from turnspan.events import ThreadStreamEvent
from turnspan.models import (
    AudioInput,
    FeedbackKind,
    ThreadMetadata,
    TranscriptionResult,
    WidgetItem,
)
from turnspan.requests import NonStreamingReq, StreamingReq
from turnspan.server import Server, StreamingResult
from turnspan.store import ThreadStore
from turnspan.turns import PreviewWidget, ReplaceWidget, Turn, _RunEvent

server_id = 0


DEFAULT_CONTEXT = RequestContext(user_id="test_user")


class EventServer[TContext](Server[TContext]):
    """Inject transport events to test the browser adapter independently of inference."""

    def __init__(
        self,
        store: ThreadStore[TContext],
        *,
        responder=None,
        agent: Agent | None = None,
        **options,
    ):
        super().__init__(
            agent or Agent(name="Transport fixture"), store=store, **options
        )
        self._test_responder = responder

    def _run_agent(self, turn: Turn[TContext]) -> AsyncIterator[_RunEvent]:
        if self._test_responder is None:
            raise AssertionError("No event fixture configured")
        return self._test_responder(turn)


def decode_event(event: bytes) -> ThreadStreamEvent:
    return TypeAdapter(ThreadStreamEvent).validate_json(event.split(b"data: ", 1)[1])


@contextmanager
def make_server(
    responder: Callable[[Turn[RequestContext]], AsyncIterator[_RunEvent]] | None = None,
    handle_feedback: Callable[[str, list[str], FeedbackKind, Any], None] | None = None,
    sync_action_callback: Callable[
        [ThreadMetadata, Action[str, Any], WidgetItem | None, Any],
        ReplaceWidget | PreviewWidget | None,
    ]
    | None = None,
    sync_action_name: str = "create_user",
    attachments: AttachmentService[RequestContext] | None = None,
    store: SQLiteStore | None = None,
    transcribe_callback: Callable[[AudioInput, Any], TranscriptionResult] | None = None,
):
    global server_id
    db_path = f"file:{server_id}?mode=memory&cache=shared"
    server_id += 1
    # Keep the shared in-memory database from being deleted when the last connection is closed
    db = sqlite3.connect(db_path, uri=True)

    class TestServer(EventServer[RequestContext]):
        def __init__(self):
            super().__init__(
                store or SQLiteStore(db_path),
                attachments=attachments,
                sync_actions={sync_action_name: self._test_sync_action}
                if sync_action_callback
                else None,
                feedback=self._test_feedback if handle_feedback else None,
                transcriber=self._test_transcribe if transcribe_callback else None,
            )

        async def _test_sync_action(
            self,
            thread: ThreadMetadata,
            action: Action[str, Any],
            sender: WidgetItem | None,
            context: Any,
        ) -> ReplaceWidget | PreviewWidget | None:
            if sync_action_callback is None:
                raise ValueError("sync_action_callback not wired up")
            return sync_action_callback(thread, action, sender, context)

        def _run_agent(self, turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
            if responder is None:
                return self._empty_responder()
            return responder(turn)

        async def _empty_responder(self) -> AsyncIterator[ThreadStreamEvent]:
            return
            yield

        async def _test_feedback(
            self,
            thread_id: str,
            item_ids: list[str],
            feedback: FeedbackKind,
            context: Any,
        ) -> None:
            if handle_feedback is None:
                return
            handle_feedback(thread_id, item_ids, feedback, context)

        async def _test_transcribe(
            self, audio_input: AudioInput, context: Any
        ) -> TranscriptionResult:
            assert transcribe_callback is not None
            return transcribe_callback(audio_input, context)

        async def process_streaming(
            self, request_obj: StreamingReq, context: Any | None = None
        ) -> list[ThreadStreamEvent]:
            result = await self.process(request_obj, context or DEFAULT_CONTEXT)
            assert isinstance(result, StreamingResult)
            return [event async for event in result]

        async def process_non_streaming(
            self, request_obj: NonStreamingReq, context: Any | None = None
        ):
            result = await self.process(request_obj, context or DEFAULT_CONTEXT)
            assert not isinstance(result, StreamingResult)
            return result

    try:
        yield TestServer()
    finally:
        db.close()
