import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import contextmanager
from typing import Any

from pydantic import TypeAdapter

from chatkit.actions import Action
from chatkit.attachments import AttachmentService
from chatkit.events import SyncCustomActionResponse, ThreadStreamEvent
from chatkit.models import (
    AudioInput,
    FeedbackKind,
    ThreadMetadata,
    TranscriptionResult,
    WidgetItem,
)
from chatkit.requests import NonStreamingReq, StreamingReq
from chatkit.server import ChatKitServer, StreamingResult
from chatkit.turns import ResponderEvent, Turn
from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore

server_id = 0


DEFAULT_CONTEXT = RequestContext(user_id="test_user")


def decode_event(event: bytes) -> ThreadStreamEvent:
    return TypeAdapter(ThreadStreamEvent).validate_json(event.split(b"data: ", 1)[1])


@contextmanager
def make_server(
    responder: Callable[[Turn[RequestContext]], AsyncIterator[ResponderEvent]]
    | None = None,
    handle_feedback: Callable[[str, list[str], FeedbackKind, Any], None] | None = None,
    sync_action_callback: Callable[
        [ThreadMetadata, Action[str, Any], WidgetItem | None, Any],
        SyncCustomActionResponse,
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

    class TestChatKitServer(ChatKitServer[RequestContext]):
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
        ) -> SyncCustomActionResponse:
            if sync_action_callback is None:
                raise ValueError("sync_action_callback not wired up")
            return sync_action_callback(thread, action, sender, context)

        def respond(self, turn: Turn[RequestContext]) -> AsyncIterator[ResponderEvent]:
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
        yield TestChatKitServer()
    finally:
        db.close()
