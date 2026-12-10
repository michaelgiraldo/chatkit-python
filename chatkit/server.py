import asyncio
import base64
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import (
    Any,
    Self,
    assert_never,
)
from uuid import uuid4

from chatkit.errors import (
    CustomStreamError,
    InvalidOperationError,
    StreamError,
    UnsupportedOperationError,
)

from . import operations
from ._browser_output import (
    browser_thread,
    browser_widget_response,
    require_visible_page,
)
from ._client_tools import require_client_tool_store
from ._reply_events import reply_events
from ._responder_stream import pull_responder
from ._stream import _close_stream, _closing_stream
from ._turn_events import stream_error_event
from ._turn_execution import finish_turn, run_turn
from .actions import Action
from .attachments import (
    AttachmentRecordStore,
    AttachmentService,
    PendingAttachment,
    ReadyAttachment,
    UploadRequest,
)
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
from .operations import StructuredInputSubmission
from .protocol import BrowserReply, EmptyResult, to_operation
from .requests import ChatKitReq
from .store import (
    ApprovalReceipt,
    ConflictError,
    NotFoundError,
    ThreadPatch,
    ThreadStore,
    _require_approval_store,
)
from .turns import (
    ApprovalTurn,
    ClientToolTurn,
    ResponderEvent,
    RetryTurn,
    StructuredInputTurn,
    Turn,
    TurnOutcome,
    TurnState,
    UserMessageTurn,
    WidgetActionTurn,
    _ExecutionEvent,
)

DEFAULT_PAGE_SIZE = 20


type Responder[TContext] = Callable[[Turn[TContext]], AsyncIterator[ResponderEvent]]
type UserMessagePreparer[TContext] = Callable[
    [ThreadMetadata, UserMessageItem, TContext], Awaitable[UserMessageItem]
]
type SyncActionHandler[TContext] = Callable[
    [ThreadMetadata, Action[str, Any], WidgetItem | None, TContext],
    Awaitable[SyncCustomActionResponse],
]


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


class ChatKitServer[TContext = Any]:
    def __init__(
        self,
        store: ThreadStore[TContext],
        *,
        responder: Responder[TContext] | None = None,
        prepare_user_message: UserMessagePreparer[TContext] | None = None,
        stream_actions: Mapping[str, Responder[TContext]] | None = None,
        sync_actions: Mapping[str, SyncActionHandler[TContext]] | None = None,
        feedback: Callable[[str, list[str], FeedbackKind, TContext], Awaitable[None]]
        | None = None,
        transcriber: Callable[[AudioInput, TContext], Awaitable[TranscriptionResult]]
        | None = None,
        attachments: AttachmentService[TContext] | None = None,
    ):
        """Configure the responder, persistence, and enabled capabilities.

        Provide a responder callback or override `respond`. Register widget
        action handlers by name with `stream_actions` or `sync_actions`.

        Use `prepare_user_message` to check or enrich new messages before
        acceptance. The callback receives the thread snapshot, the proposed
        message with resolved attachments, and the app's request context. It
        must preserve the message identity and verified attachment IDs.
        Raise `InvalidOperationError` to reject the message before saving it
        or starting a turn. Retries and continuations use their stored inputs.
        """
        if responder is None and type(self).respond is ChatKitServer.respond:
            raise TypeError("ChatKitServer requires a responder.")
        self._responder = responder
        self._prepare_user_message = prepare_user_message
        self._stream_actions = dict(stream_actions or {})
        self._sync_actions = dict(sync_actions or {})
        self._feedback = feedback
        self._transcriber = transcriber
        self._local_responses: dict[str, set[asyncio.Event]] = {}
        self.store = store
        self._attachments = attachments
        if attachments is not None and not isinstance(store, AttachmentRecordStore):
            raise TypeError(
                "Attachments require a conversation store with attachment records."
            )

    def _require_attachments(
        self,
    ) -> tuple[AttachmentService[TContext], AttachmentRecordStore[TContext]]:
        if self._attachments is None or not isinstance(
            self.store, AttachmentRecordStore
        ):
            raise UnsupportedOperationError("Attachments are unavailable.")
        return self._attachments, self.store

    async def register_uploaded_attachment(
        self, attachment: Attachment, context: TContext
    ) -> Attachment:
        """Register verified bytes after an app-owned direct upload."""
        service, records = self._require_attachments()
        attachment = attachment.model_copy(
            update={"upload_descriptor": None, "thread_id": None}
        )
        reference = await service.files.verify_upload(attachment, context)
        if not reference:
            raise ConflictError("The attachment upload is not complete.")
        await records.create_attachment_record(
            ReadyAttachment(attachment=attachment, file_reference=reference), context
        )
        return attachment

    def respond(self, turn: Turn[TContext]) -> AsyncIterator[ResponderEvent]:
        """Stream replies for a message, continuation, or retry."""
        if self._responder is None:
            raise NotImplementedError("No responder is configured.")
        return self._responder(turn)

    async def _response_events(
        self, turn: Turn[TContext]
    ) -> AsyncIterator[_ExecutionEvent]:
        handler = (
            self._stream_actions[turn.input.action.type]
            if isinstance(turn.input, WidgetActionTurn)
            else self.respond
        )
        thread_id = turn.thread.id
        changed = asyncio.Event()
        active = self._local_responses.setdefault(thread_id, set())
        active.add(changed)

        async def require_current() -> None:
            await self.store.require_current_turn(thread_id, turn.id, turn.context)

        try:
            changed.set()
            async with _closing_stream(
                pull_responder(
                    lambda: reply_events(handler(turn), self.store, turn),
                    changed,
                    require_current,
                )
            ) as events:
                async for event in events:
                    yield event
        finally:
            active.remove(changed)
            if not active:
                del self._local_responses[thread_id]

    def _notify_local_responses(self, thread_id: str) -> None:
        for changed in self._local_responses.get(thread_id, ()):
            changed.set()

    async def approve(
        self,
        thread_id: str,
        approval_turn_id: str,
        decisions: Mapping[str, bool],
        context: TContext,
    ) -> ApprovalReceipt:
        """Record the review and return the durable successor's ID and state.

        Call this from an application endpoint after authenticating and
        authorizing the reviewer. Key the decisions by the IDs returned by
        the store's `load_pending_approval`. Retrying the same decisions
        returns the same successor.
        """
        store = _require_approval_store(self.store)
        review = MappingProxyType(dict(decisions))
        receipt = await store.claim_approval(
            thread_id, approval_turn_id, review, context, next_turn_id=uuid4().hex
        )
        self._notify_local_responses(thread_id)
        return receipt

    async def continue_approval(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> StreamingResult:
        """Open an accepted approval successor in the caller's thread scope."""
        store = _require_approval_store(self.store)
        thread = await store.load_thread(thread_id, context)
        approval = await store.load_accepted_approval(thread_id, turn_id, context)
        return self._respond_to_turn(Turn(thread, approval, context, turn_id))

    async def resume_approval(
        self,
        thread_id: str,
        approval_turn_id: str,
        decisions: Mapping[str, bool],
        context: TContext,
    ) -> StreamingResult:
        """Accept the approval and open its stream in one application call."""
        receipt = await self.approve(thread_id, approval_turn_id, decisions, context)
        return await self.continue_approval(thread_id, receipt.turn_id, context)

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
        self, turn: Turn[TContext], patch: ThreadPatch
    ) -> ThreadUpdatedEvent:
        """Apply the active turn's patch and return its browser event."""
        updated = await self.store.patch_thread(
            turn.thread.id, patch, turn.context, turn_id=turn.id
        )
        return ThreadUpdatedEvent(thread=browser_thread(updated))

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
    ) -> StreamingResult | BrowserReply:
        """Process a validated request. Resolve streaming inputs before returning."""
        logger.info("Received request op: %s", request.type)
        return await self.execute(to_operation(request), context)

    async def execute(
        self, operation: operations.Operation, context: TContext
    ) -> StreamingResult | BrowserReply:
        """Execute a typed conversation operation."""
        if not operations.is_streaming_operation(operation):
            return await self._process_non_streaming(operation, context)
        try:
            return await self._prepare_streaming(operation, context)
        except (CustomStreamError, StreamError) as error:
            event = stream_error_event(error)

            async def rejection() -> AsyncIterator[ThreadStreamEvent]:
                yield event

            return StreamingResult(rejection())

    async def _process_non_streaming(
        self, request: operations.ImmediateOperation, context: TContext
    ) -> BrowserReply:
        match request:
            case operations.ReadThread():
                return await self._load_thread_with_first_page(
                    request.thread_id, context
                )
            case operations.ListThreads():
                threads = await self.store.load_threads(
                    limit=request.limit or DEFAULT_PAGE_SIZE,
                    after=request.after,
                    order=request.order,
                    context=context,
                )
                return Page(
                    has_more=threads.has_more,
                    after=threads.after,
                    data=[browser_thread(thread) for thread in threads.data],
                )
            case operations.RecordFeedback():
                if self._feedback is not None:
                    await self._feedback(
                        request.thread_id, request.item_ids, request.kind, context
                    )
                return EmptyResult()
            case operations.PrepareAttachmentUpload():
                service, records = self._require_attachments()
                if service.prepare_upload is None:
                    raise UnsupportedOperationError(
                        "Two-phase attachment uploads are unavailable."
                    )
                prepared = await service.prepare_upload(
                    UploadRequest(request.name, request.size, request.mime_type),
                    context,
                )
                attachment = prepared.attachment.model_copy(
                    update={"upload_descriptor": None, "thread_id": None}
                )
                await records.create_attachment_record(
                    PendingAttachment(attachment=attachment), context
                )
                return attachment.model_copy(
                    update={"upload_descriptor": prepared.target}
                )
            case operations.DeleteAttachment():
                service, records = self._require_attachments()
                claim = await records.begin_attachment_deletion(
                    request.attachment_id, context=context
                )
                await service.files.delete_attachment(
                    claim.attachment.id, context=context
                )
                await records.finish_attachment_deletion(
                    claim.attachment.id, claim.claim_id, context=context
                )
                return EmptyResult()
            case operations.TranscribeAudio():
                if self._transcriber is None:
                    raise UnsupportedOperationError("Transcription is unavailable.")
                try:
                    audio_bytes = base64.b64decode(request.audio_base64, validate=True)
                except ValueError as error:
                    raise InvalidOperationError(
                        "Audio must be Base64 encoded."
                    ) from error
                return await self._transcriber(
                    AudioInput(data=audio_bytes, mime_type=request.mime_type),
                    context,
                )
            case operations.ListThreadItems():
                items = await self.store.load_thread_items(
                    request.thread_id,
                    limit=request.limit or DEFAULT_PAGE_SIZE,
                    order=request.order,
                    after=request.after,
                    context=context,
                    include_hidden=False,
                )
                return require_visible_page(items)
            case operations.RenameThread():
                updated = await self.store.patch_thread(
                    request.thread_id, {"title": request.title}, context
                )
                return browser_thread(updated)
            case operations.DeleteThread():
                await self.store.delete_thread(request.thread_id, context=context)
                self._notify_local_responses(request.thread_id)
                return EmptyResult()
            case operations.RunWidgetAction():
                return await self._process_sync_custom_action(request, context)
            case _:
                assert_never(request)

    async def _prepare_streaming(
        self, request: operations.StreamingOperation, context: TContext
    ) -> StreamingResult:
        turn_id = str(uuid4())
        match request:
            case operations.CreateThread():
                thread = ThreadMetadata(
                    id=self.store.generate_thread_id(context),
                    created_at=datetime.now(UTC),
                )
                user_message, verified = await self._build_user_message_item(
                    request.input, thread, context
                )
                return await self._accept_user_message(
                    Turn(thread, UserMessageTurn(user_message), context, id=turn_id),
                    create_thread=True,
                    verified_attachments=verified,
                )

            case operations.AddUserMessage():
                thread = await self.store.load_thread(
                    request.thread_id, context=context
                )
                user_message, verified = await self._build_user_message_item(
                    request.input, thread, context
                )
                return await self._accept_user_message(
                    Turn(thread, UserMessageTurn(user_message), context, id=turn_id),
                    verified_attachments=verified,
                )

            case operations.ResumeClientTool():
                store = require_client_tool_store(self.store)
                thread, completed, invocation = await store.claim_client_tool(
                    request.thread_id,
                    request.result.item_id,
                    request.result.output,
                    context,
                    next_turn_id=turn_id,
                )

                return self._respond_to_turn(
                    Turn(
                        thread,
                        ClientToolTurn(completed, invocation),
                        context,
                        id=turn_id,
                    )
                )

            case operations.SubmitForm():
                thread = await self.store.load_thread(
                    request.thread_id, context=context
                )
                item = await self.store.load_item(
                    request.thread_id,
                    request.item_id,
                    context=context,
                )
                if not isinstance(item, StructuredInputItem):
                    raise InvalidOperationError(
                        "The requested item does not accept structured input."
                    )

                updated_item = self._apply_structured_input_submission(
                    item,
                    request.input,
                )
                await self.store.claim_pending_item(
                    thread.id, item, updated_item, context, next_turn_id=turn_id
                )

                return self._respond_to_turn(
                    Turn(thread, StructuredInputTurn(updated_item), context, id=turn_id)
                )

            case operations.RetryResponse():
                thread_metadata = await self.store.load_thread(
                    request.thread_id, context=context
                )

                user_message_item = await self.store.truncate_after(
                    thread_metadata.id,
                    request.item_id,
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

            case operations.StreamWidgetAction():
                if request.action.type not in self._stream_actions:
                    raise UnsupportedOperationError(
                        "This streaming action is unavailable."
                    )
                thread_metadata = await self.store.load_thread(
                    request.thread_id, context=context
                )

                item: ThreadItem | None = None
                if request.item_id:
                    item = await self.store.load_item(
                        request.thread_id,
                        request.item_id,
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
                        WidgetActionTurn(action=request.action, sender=item),
                        context,
                        id=turn_id,
                    )
                )

            case _:
                assert_never(request)

    async def _process_sync_custom_action(
        self, request: operations.RunWidgetAction, context: TContext
    ) -> SyncCustomActionResponse:
        handler = self._sync_actions.get(request.action.type)
        if handler is None:
            raise UnsupportedOperationError("This synchronous action is unavailable.")
        thread_metadata = await self.store.load_thread(
            request.thread_id, context=context
        )

        item: ThreadItem | None = None
        if request.item_id:
            item = await self.store.load_item(
                request.thread_id,
                request.item_id,
                context=context,
            )

        if item and not isinstance(item, WidgetItem):
            raise InvalidOperationError("A custom action needs a widget sender.")
        response = await handler(
            thread_metadata,
            request.action,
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
        verified_attachments: tuple[ReadyAttachment, ...] = (),
    ) -> StreamingResult:
        assert isinstance(turn.input, UserMessageTurn)
        item = turn.input.message
        await self.store.begin_turn(
            turn.thread.id,
            turn.id,
            turn.context,
            message=item,
            create_thread=turn.thread if create_thread else None,
            verified_attachments=verified_attachments,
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
        self._notify_local_responses(turn.thread.id)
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

        async def close_before_start() -> None:
            if isinstance(turn.input, ApprovalTurn):
                # Other streams may have opened the same receipt. Leave its
                # startable state in storage and report what it records now.
                try:
                    result._final_state = await self.store.load_turn_state(
                        turn.thread.id, turn.id, turn.context
                    )
                except NotFoundError:
                    pass
            else:
                await settle(TurnOutcome.CANCELLED)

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
            on_close_before_start=close_before_start,
        )
        return result

    async def _build_user_message_item(
        self, input: UserMessageInput, thread: ThreadMetadata, context: TContext
    ) -> tuple[UserMessageItem, tuple[ReadyAttachment, ...]]:
        verified = []
        if input.attachments:
            service, records = self._require_attachments()
            for attachment_id in input.attachments:
                verified.append(await service.resolve(records, attachment_id, context))
        item = UserMessageItem(
            id=self.store.generate_item_id("message", thread, context),
            content=input.content,
            thread_id=thread.id,
            attachments=[
                record.attachment.model_copy(update={"thread_id": thread.id})
                for record in verified
            ],
            quoted_text=input.quoted_text,
            inference_options=input.inference_options,
            created_at=datetime.now(UTC),
        )
        identity = (item.id, item.thread_id, item.created_at)
        prepared = (
            await self._prepare_user_message(
                thread.model_copy(deep=True), item.model_copy(deep=True), context
            )
            if self._prepare_user_message is not None
            else item
        )
        if (prepared.id, prepared.thread_id, prepared.created_at) != identity:
            raise ValueError("prepare_user_message must preserve message identity")
        if [attachment.id for attachment in prepared.attachments] != input.attachments:
            raise ValueError(
                "prepare_user_message must preserve verified attachment IDs"
            )
        return prepared, tuple(verified)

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
