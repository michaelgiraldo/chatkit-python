import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import contextmanager
from typing import Any

from pydantic import TypeAdapter

from chatkit.actions import Action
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
from chatkit.store import AttachmentStore, AttachmentStores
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
    action_callback: Callable[
        [ThreadMetadata, Action[str, Any], WidgetItem | None, Any, str],
        AsyncIterator[ResponderEvent],
    ]
    | None = None,
    sync_action_callback: Callable[
        [ThreadMetadata, Action[str, Any], WidgetItem | None, Any],
        SyncCustomActionResponse,
    ]
    | None = None,
    attachment_store: AttachmentStore[RequestContext] | None = None,
    transcribe_callback: Callable[[AudioInput, Any], TranscriptionResult] | None = None,
):
    global server_id
    db_path = f"file:{server_id}?mode=memory&cache=shared"
    server_id += 1
    # Keep the shared in-memory database from being deleted when the last connection is closed
    db = sqlite3.connect(db_path, uri=True)

    class TestChatKitServer(ChatKitServer[RequestContext]):
        def __init__(self):
            store = SQLiteStore(db_path)
            attachments = (
                AttachmentStores(files=attachment_store, metadata=store)
                if attachment_store is not None
                else None
            )
            super().__init__(store, attachments=attachments)

        def action(
            self,
            thread: ThreadMetadata,
            action: Action[str, Any],
            sender: WidgetItem | None,
            context: Any,
            *,
            turn_id: str,
        ) -> AsyncIterator[ResponderEvent]:
            if action_callback is None:
                raise ValueError("action_callback not wired up")
            return action_callback(thread, action, sender, context, turn_id)

        async def sync_action(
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

        async def add_feedback(
            self,
            thread_id: str,
            item_ids: list[str],
            feedback: FeedbackKind,
            context: Any,
        ) -> None:
            if handle_feedback is None:
                return
            handle_feedback(thread_id, item_ids, feedback, context)

        async def transcribe(
            self, audio_input: AudioInput, context: Any
        ) -> TranscriptionResult:
            if transcribe_callback is None:
                return await super().transcribe(audio_input, context)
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
