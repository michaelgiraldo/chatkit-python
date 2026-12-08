import asyncio
import base64
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import (
    Any,
    ClassVar,
    Self,
    assert_never,
)
from uuid import uuid4

from pydantic import BaseModel

from chatkit.errors import (
    CustomStreamError,
    InvalidOperationError,
    StreamError,
    UnsupportedOperationError,
)

from ._browser_output import (
    browser_thread,
    browser_widget_response,
    require_visible_page,
)
from ._client_tools import require_client_tool_store
from ._stream import _close_stream
from ._turn_events import stream_error_event
from ._turn_execution import finish_turn, run_turn
from .actions import Action
from .events import (
    StreamOptions,
    SyncCustomActionResponse,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadStreamEvent,
    ThreadUpdatedEvent,
)
from .logger import logger
from .models import (
    AssistantMessageItem,
    Attachment,
    AudioInput,
    ClientToolCallItem,
    FeedbackKind,
    Page,
    SDKHiddenContextItem,
    StructuredInputAnswer,
    StructuredInputItem,
    StructuredInputMultipleChoice,
    Thread,
    ThreadItem,
    ThreadMetadata,
    TranscriptionResult,
    UserMessageInput,
    UserMessageItem,
    WidgetItem,
)
from .requests import (
    AttachmentsCreateReq,
    AttachmentsDeleteReq,
    ChatKitReq,
    InputTranscribeReq,
    ItemsFeedbackReq,
    ItemsListReq,
    NonStreamingReq,
    StreamingReq,
    StructuredInputSubmission,
    ThreadsAddClientToolOutputReq,
    ThreadsAddStructuredInputReq,
    ThreadsAddUserMessageReq,
    ThreadsCreateReq,
    ThreadsCustomActionReq,
    ThreadsDeleteReq,
    ThreadsGetByIdReq,
    ThreadsListReq,
    ThreadsRetryAfterItemReq,
    ThreadsSyncCustomActionReq,
    ThreadsUpdateReq,
    is_streaming_req,
)
from .store import (
    AttachmentStores,
    ConflictError,
    ThreadPatch,
    ThreadStore,
    TwoPhaseAttachmentStore,
)
from .turns import (
    ApprovalCheckpoint,
    ClientToolTurn,
    ResponderEvent,
    RetryTurn,
    StructuredInputTurn,
    Turn,
    TurnOutcome,
    TurnState,
    UserMessageTurn,
    WidgetActionTurn,
)

DEFAULT_PAGE_SIZE = 20


class StreamingResult(AsyncIterator[ThreadStreamEvent]):
    """A single-owner stream. Accepted turns expose their thread and turn IDs."""

    def __init__(
        self,
        stream: AsyncIterator[ThreadStreamEvent],
        *,
        thread_id: str | None = None,
        turn_id: str | None = None,
        on_close_before_start: Callable[[], Awaitable[object]] | None = None,
    ):
        self.thread_id = thread_id
        self.turn_id = turn_id
        self._stream = stream
        self._on_close_before_start = on_close_before_start
        self._final_state: TurnState | None = None
        self._reading = False
        self._closed = False
        self._close_lock = asyncio.Lock()

    @property
    def final_state(self) -> TurnState | None:
        """The state returned by turn persistence when the stream ends or closes.

        This is also `None` if the request never accepted a turn or its record
        was deleted before finalization.
        """
        return self._final_state

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def __anext__(self) -> ThreadStreamEvent:
        if self._closed:
            raise StopAsyncIteration
        if self._reading:
            raise RuntimeError("A ChatKit stream allows only one active read.")
        self._reading = True
        self._on_close_before_start = None
        try:
            return await anext(self._stream)
        finally:
            self._reading = False

    async def aclose(self) -> None:
        """Close the stream after any active read has exited."""
        async with self._close_lock:
            if self._reading:
                raise RuntimeError(
                    "Stop the active ChatKit stream read before closing."
                )
            try:
                if not self._closed:
                    self._closed = True
                    await _close_stream(self._stream)
            finally:
                if self._on_close_before_start is not None:
                    await self._on_close_before_start()
                    self._on_close_before_start = None


class EmptyResult(BaseModel):
    """An acknowledgement without response fields."""


type ImmediateResult = (
    Thread
    | Page[Thread]
    | Page[ThreadItem]
    | Attachment
    | TranscriptionResult
    | SyncCustomActionResponse
    | EmptyResult
)


class ChatKitServer[TContext = Any](ABC):
    supports_streaming_actions: ClassVar[bool] = False
    """Set to true when `respond` handles `WidgetActionTurn` inputs."""

    def __init__(
        self,
        store: ThreadStore[TContext],
        *,
        attachments: AttachmentStores[TContext] | None = None,
    ):
        """Configure thread persistence and optional attachment capabilities."""
        self.store = store
        self._attachments = attachments

    def _require_attachments(self) -> AttachmentStores[TContext]:
        if self._attachments is None:
            raise UnsupportedOperationError("Attachments are unavailable.")
        return self._attachments

    @abstractmethod
    def respond(self, turn: Turn[TContext]) -> AsyncIterator[ResponderEvent]:
        """Stream events for a message, continuation, retry, or enabled widget action."""
        pass

    async def prepare_user_message(
        self, thread: ThreadMetadata, item: UserMessageItem, context: TContext
    ) -> UserMessageItem:
        """Validate or enrich a new user message before the server saves it.

        The thread snapshot and resolved attachments are available. For a new
        thread, the snapshot has an ID and has yet to be saved. Return the item
        with its original ID, thread ID, and creation time.

        Raise `InvalidOperationError` for a request error (HTTP 422 with the
        FastAPI adapter), or `CustomStreamError` for a user-facing error event.
        A rejected message produces no thread, attachment, or message writes.
        Retries and continuations use their stored inputs.
        """
        return item

    async def save_approval_checkpoint(
        self,
        thread: ThreadMetadata,
        turn_id: str,
        checkpoint: ApprovalCheckpoint,
        context: TContext,
    ) -> None:
        """Save the paused run privately for an authorized reviewer to resume."""
        raise UnsupportedOperationError(
            "Override save_approval_checkpoint to handle runs that require approval."
        )

    async def on_turn_finished(  # noqa: B027
        self, turn: Turn[TContext], outcome: TurnOutcome
    ) -> None:
        """Observe a turn's terminal outcome after server persistence or cleanup.

        A waiting turn has a pending browser tool, form, or saved approval checkpoint.
        Completion describes server processing, not delivery to a browser. Exceptions
        raised by this hook are logged.
        """
        pass

    async def update_thread(
        self,
        thread_id: str,
        patch: ThreadPatch,
        context: TContext,
        *,
        turn_id: str,
    ) -> ThreadUpdatedEvent:
        """Apply a patch as the active responder and return its browser event."""
        updated = await self.store.patch_thread(
            thread_id, patch, context, turn_id=turn_id
        )
        return ThreadUpdatedEvent(thread=browser_thread(updated))

    async def add_feedback(  # noqa: B027
        self,
        thread_id: str,
        item_ids: list[str],
        feedback: FeedbackKind,
        context: TContext,
    ) -> None:
        """Persist user feedback for one or more thread items."""
        pass

    async def transcribe(  # noqa: B027
        self, audio_input: AudioInput, context: TContext
    ) -> TranscriptionResult:
        """Transcribe speech audio to text (dictation).

        Audio bytes are in `audio_input.data`. The raw MIME type is `audio_input.mime_type`; use
        `audio_input.media_type` for the base media type (one of: `audio/webm`, `audio/ogg`, `audio/mp4`).

        Args:
            audio_input: Audio bytes plus MIME type metadata for transcription.
            context: Arbitrary per-request context provided by the caller.

        Returns:
            A `TranscriptionResult` whose `text` is what should appear in the composer.
        """
        raise NotImplementedError(
            "transcribe() must be overridden to support the input.transcribe request."
        )

    async def sync_action(
        self,
        thread: ThreadMetadata,
        action: Action[str, Any],
        sender: WidgetItem | None,
        context: TContext,
    ) -> SyncCustomActionResponse:
        """Handle a widget or client-dispatched action and return a SyncCustomActionResponse."""
        raise NotImplementedError(
            "The sync_action() method must be overridden to react to sync actions. "
            "See https://michaelgiraldo.github.io/chatkit-python/guides/build-interactive-responses-with-widgets/#handle-widget-actions"
        )

    def get_stream_options(
        self, thread: ThreadMetadata, context: TContext
    ) -> StreamOptions:
        """
        Return stream-level runtime options. Allows the user to cancel the stream by default.
        Override this method to customize behavior.
        """
        return StreamOptions(allow_cancel=True)

    async def handle_stream_cancelled(
        self,
        thread: ThreadMetadata,
        pending_items: list[ThreadItem],
        context: TContext,
        *,
        turn_id: str,
    ):
        """Perform custom cleanup / stop inference when a stream is cancelled.
        Updates you make here will not be reflected in the UI until a reload.

        The default implementation persists any non-empty pending assistant messages
        to the thread but does not auto-save pending widget items or workflow items.

        Args:
            thread: The thread that was being processed.
            pending_items: Items that were not done streaming at cancellation time.
            context: Arbitrary per-request context provided by the caller.
            turn_id: The turn being cancelled. Use it to fence cleanup writes.
        """
        pending_assistant_message_items: list[AssistantMessageItem] = [
            item for item in pending_items if isinstance(item, AssistantMessageItem)
        ]
        for item in pending_assistant_message_items:
            is_empty = len(item.content) == 0 or all(
                (not content.text.strip()) for content in item.content
            )
            if not is_empty:
                await self.store.add_thread_item(
                    thread.id, item, context=context, turn_id=turn_id
                )

        # Add a hidden context item to the thread to indicate that the stream was cancelled.
        # Otherwise, depending on the timing of the cancellation, subsequent responses may
        # attempt to continue the cancelled response.
        await self.store.add_thread_item(
            thread.id,
            SDKHiddenContextItem(
                thread_id=thread.id,
                created_at=datetime.now(UTC),
                id=self.store.generate_item_id("sdk_hidden_context", thread, context),
                content="The user cancelled the stream. Stop responding to the prior request.",
            ),
            context=context,
            turn_id=turn_id,
        )

    async def process(
        self, request: ChatKitReq, context: TContext
    ) -> StreamingResult | ImmediateResult:
        """Process a validated request. Resolve streaming inputs before returning."""
        logger.info("Received request op: %s", request.type)
        if not is_streaming_req(request):
            return await self._process_non_streaming(request, context)
        try:
            return await self._prepare_streaming(request, context)
        except (CustomStreamError, StreamError) as error:
            event = stream_error_event(error)

            async def rejection() -> AsyncIterator[ThreadStreamEvent]:
                yield event

            return StreamingResult(rejection())

    async def _process_non_streaming(
        self, request: NonStreamingReq, context: TContext
    ) -> ImmediateResult:
        match request:
            case ThreadsGetByIdReq():
                return await self._load_thread_with_first_page(
                    request.params.thread_id, context
                )
            case ThreadsListReq():
                params = request.params
                threads = await self.store.load_threads(
                    limit=params.limit or DEFAULT_PAGE_SIZE,
                    after=params.after,
                    order=params.order,
                    context=context,
                )
                return Page(
                    has_more=threads.has_more,
                    after=threads.after,
                    data=[browser_thread(thread) for thread in threads.data],
                )
            case ItemsFeedbackReq():
                await self.add_feedback(
                    request.params.thread_id,
                    request.params.item_ids,
                    request.params.kind,
                    context,
                )
                return EmptyResult()
            case AttachmentsCreateReq():
                attachments = self._require_attachments()
                if not isinstance(attachments.files, TwoPhaseAttachmentStore):
                    raise UnsupportedOperationError(
                        "Two-phase attachment uploads are unavailable."
                    )
                attachment = await attachments.files.create_attachment(
                    request.params, context
                )
                await attachments.metadata.save_attachment(attachment, context=context)
                return attachment
            case AttachmentsDeleteReq():
                attachments = self._require_attachments()
                attachment = await attachments.metadata.load_attachment(
                    request.params.attachment_id, context=context
                )
                await attachments.files.delete_attachment(
                    attachment.id, context=context
                )
                await attachments.metadata.delete_attachment(
                    attachment.id, context=context
                )
                return EmptyResult()
            case InputTranscribeReq():
                if type(self).transcribe is ChatKitServer.transcribe:
                    raise UnsupportedOperationError("Transcription is unavailable.")
                try:
                    audio_bytes = base64.b64decode(
                        request.params.audio_base64, validate=True
                    )
                except ValueError as error:
                    raise InvalidOperationError(
                        "Audio must be Base64 encoded."
                    ) from error
                return await self.transcribe(
                    AudioInput(data=audio_bytes, mime_type=request.params.mime_type),
                    context=context,
                )
            case ItemsListReq():
                items_list_params = request.params
                items = await self.store.load_thread_items(
                    items_list_params.thread_id,
                    limit=items_list_params.limit or DEFAULT_PAGE_SIZE,
                    order=items_list_params.order,
                    after=items_list_params.after,
                    context=context,
                    include_hidden=False,
                )
                return require_visible_page(items)
            case ThreadsUpdateReq():
                updated = await self.store.patch_thread(
                    request.params.thread_id, {"title": request.params.title}, context
                )
                return browser_thread(updated)
            case ThreadsDeleteReq():
                await self.store.delete_thread(
                    request.params.thread_id, context=context
                )
                return EmptyResult()
            case ThreadsSyncCustomActionReq():
                return await self._process_sync_custom_action(request, context)
            case _:
                assert_never(request)

    async def _prepare_streaming(
        self, request: StreamingReq, context: TContext
    ) -> StreamingResult:
        turn_id = str(uuid4())
        match request:
            case ThreadsCreateReq():
                thread = ThreadMetadata(
                    id=self.store.generate_thread_id(context),
                    created_at=datetime.now(UTC),
                )
                user_message = await self._build_user_message_item(
                    request.params.input, thread, context
                )
                return await self._accept_user_message(
                    Turn(thread, UserMessageTurn(user_message), context, id=turn_id),
                    create_thread=True,
                )

            case ThreadsAddUserMessageReq():
                thread = await self.store.load_thread(
                    request.params.thread_id, context=context
                )
                user_message = await self._build_user_message_item(
                    request.params.input, thread, context
                )
                return await self._accept_user_message(
                    Turn(thread, UserMessageTurn(user_message), context, id=turn_id),
                )

            case ThreadsAddClientToolOutputReq():
                store = require_client_tool_store(self.store)
                thread = await store.load_thread(
                    request.params.thread_id, context=context
                )
                result = request.params.result
                status = await store.load_client_tool_status(
                    thread.id, result.item_id, context
                )
                if status != "pending":
                    raise ConflictError("The client tool call is no longer pending.")

                tool_call = await store.load_item(
                    thread.id, result.item_id, context=context
                )
                if (
                    not isinstance(tool_call, ClientToolCallItem)
                    or tool_call.id != result.item_id
                    or tool_call.thread_id != thread.id
                ):
                    raise InvalidOperationError(
                        "The requested item does not accept a client tool result."
                    )
                if tool_call.status != "pending":
                    raise ConflictError("The client tool call is no longer pending.")

                completed = tool_call.model_copy(
                    update={"output": result.output, "status": "completed"}
                )
                invocation = await store.claim_pending_item(
                    thread.id, tool_call, completed, context, next_turn_id=turn_id
                )
                if invocation is None:
                    raise ConflictError("The client tool has no executable invocation.")

                return self._respond_to_turn(
                    Turn(
                        thread,
                        ClientToolTurn(completed, invocation),
                        context,
                        id=turn_id,
                    )
                )

            case ThreadsAddStructuredInputReq():
                thread = await self.store.load_thread(
                    request.params.thread_id, context=context
                )
                item = await self.store.load_item(
                    request.params.thread_id,
                    request.params.item_id,
                    context=context,
                )
                if not isinstance(item, StructuredInputItem):
                    raise InvalidOperationError(
                        "The requested item does not accept structured input."
                    )

                updated_item = self._apply_structured_input_submission(
                    item,
                    request.params.input,
                )
                await self.store.claim_pending_item(
                    thread.id, item, updated_item, context, next_turn_id=turn_id
                )

                return self._respond_to_turn(
                    Turn(thread, StructuredInputTurn(updated_item), context, id=turn_id)
                )

            case ThreadsRetryAfterItemReq():
                thread_metadata = await self.store.load_thread(
                    request.params.thread_id, context=context
                )

                user_message_item = await self.store.truncate_after(
                    thread_metadata.id,
                    request.params.item_id,
                    context,
                    next_turn_id=turn_id,
                )
                return self._respond_to_turn(
                    Turn(
                        thread_metadata,
                        RetryTurn(user_message_item),
                        context,
                        id=turn_id,
                    )
                )

            case ThreadsCustomActionReq():
                if not self.supports_streaming_actions:
                    raise UnsupportedOperationError(
                        "Streaming actions are unavailable."
                    )
                thread_metadata = await self.store.load_thread(
                    request.params.thread_id, context=context
                )

                item: ThreadItem | None = None
                if request.params.item_id:
                    item = await self.store.load_item(
                        request.params.thread_id,
                        request.params.item_id,
                        context=context,
                    )

                if item and not isinstance(item, WidgetItem):
                    raise InvalidOperationError(
                        "A custom action needs a widget sender."
                    )

                await self.store.begin_turn(thread_metadata.id, turn_id, context)
                return self._respond_to_turn(
                    Turn(
                        thread_metadata,
                        WidgetActionTurn(action=request.params.action, sender=item),
                        context,
                        id=turn_id,
                    )
                )

            case _:
                assert_never(request)

    async def _process_sync_custom_action(
        self, request: ThreadsSyncCustomActionReq, context: TContext
    ) -> SyncCustomActionResponse:
        if type(self).sync_action is ChatKitServer.sync_action:
            raise UnsupportedOperationError("Synchronous actions are unavailable.")
        thread_metadata = await self.store.load_thread(
            request.params.thread_id, context=context
        )

        item: ThreadItem | None = None
        if request.params.item_id:
            item = await self.store.load_item(
                request.params.thread_id,
                request.params.item_id,
                context=context,
            )

        if item and not isinstance(item, WidgetItem):
            raise InvalidOperationError("A custom action needs a widget sender.")
        response = await self.sync_action(
            thread_metadata,
            request.params.action,
            item,
            context,
        )
        return browser_widget_response(response)

    def _apply_structured_input_submission(
        self,
        item: StructuredInputItem,
        submission: StructuredInputSubmission,
    ) -> StructuredInputItem:
        if item.status != "pending":
            raise ConflictError("The thread is not waiting for this form.")

        updated_item = item.model_copy(deep=True)
        questions_by_id = {question.id: question for question in updated_item.inputs}
        submitted_question_ids = set(submission.answers)
        unknown_question_ids = submitted_question_ids.difference(questions_by_id)
        if unknown_question_ids:
            unknown = ", ".join(sorted(unknown_question_ids))
            logger.warning(
                f"Structured input item {item.id} received unknown question id(s), ignoring: {unknown}"
            )

        for question in updated_item.inputs:
            answer = submission.answers.get(question.id)

            if (
                submission.status == "skipped"
                or answer is None
                or answer.skipped
                or not answer.values
            ):
                question.answer = StructuredInputAnswer(skipped=True)
                continue

            values = answer.values
            if isinstance(question, StructuredInputMultipleChoice):
                if not question.multiple:
                    values = values[:1]

            question.answer = StructuredInputAnswer(values=values)

        updated_item.status = submission.status
        return updated_item

    async def _accept_user_message(
        self,
        turn: Turn[TContext],
        *,
        create_thread: bool = False,
    ) -> StreamingResult:
        assert isinstance(turn.input, UserMessageTurn)
        item = turn.input.message
        for attachment in item.attachments:
            await self._require_attachments().metadata.save_attachment(
                attachment, context=turn.context
            )
        await self.store.begin_turn(
            turn.thread.id,
            turn.id,
            turn.context,
            message=item,
            create_thread=turn.thread if create_thread else None,
        )
        initial_events: list[ThreadStreamEvent] = []
        if create_thread:
            initial_events.append(
                ThreadCreatedEvent(thread=browser_thread(turn.thread))
            )
        initial_events.append(ThreadItemDoneEvent(item=item))
        return self._respond_to_turn(turn, initial_events=initial_events)

    def _respond_to_turn(
        self,
        turn: Turn[TContext],
        *,
        initial_events: list[ThreadStreamEvent] | None = None,
    ) -> StreamingResult:
        # The store applied the replacement when it accepted the form.
        form_update = (
            ThreadItemReplacedEvent(item=turn.input.item)
            if isinstance(turn.input, StructuredInputTurn)
            else None
        )

        async def settle(outcome: TurnOutcome) -> TurnState | None:
            result._final_state = await finish_turn(
                self.store, turn.thread.id, turn.id, outcome, turn.context
            )
            return result._final_state

        result = StreamingResult(
            run_turn(
                self,
                turn,
                settle=settle,
                initial_events=initial_events,
                form_update=form_update,
            ),
            thread_id=turn.thread.id,
            turn_id=turn.id,
            on_close_before_start=lambda: settle(TurnOutcome.CANCELLED),
        )
        return result

    async def _build_user_message_item(
        self, input: UserMessageInput, thread: ThreadMetadata, context: TContext
    ) -> UserMessageItem:
        item = UserMessageItem(
            id=self.store.generate_item_id("message", thread, context),
            content=input.content,
            thread_id=thread.id,
            attachments=[
                (
                    await self._require_attachments().metadata.load_attachment(
                        attachment_id, context
                    )
                ).model_copy(update={"thread_id": thread.id})
                for attachment_id in input.attachments
            ],
            quoted_text=input.quoted_text,
            inference_options=input.inference_options,
            created_at=datetime.now(UTC),
        )
        identity = (item.id, item.thread_id, item.created_at)
        prepared = await self.prepare_user_message(thread, item, context)
        if (prepared.id, prepared.thread_id, prepared.created_at) != identity:
            raise ValueError("prepare_user_message must preserve message identity")
        return prepared

    async def _load_thread_with_first_page(
        self, thread_id: str, context: TContext
    ) -> Thread:
        thread_meta = await self.store.load_thread(thread_id, context=context)
        thread_items = await self.store.load_thread_items(
            thread_id,
            after=None,
            limit=DEFAULT_PAGE_SIZE,
            order="asc",
            context=context,
            include_hidden=False,
        )
        return browser_thread(thread_meta, stored_page=thread_items)
