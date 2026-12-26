import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from inspect import iscoroutinefunction
from types import MappingProxyType, TracebackType
from typing import (
    Any,
    Literal,
    Self,
    assert_never,
)
from uuid import uuid4

from agents import Agent, RunConfig

from turnspan.errors import (
    ConfigurationError,
    InvalidOperationError,
    InvalidRequestError,
    UnsupportedOperationError,
)

from . import operations
from ._agent_checkpoints import summarize_pending_reviews
from ._agent_runtime import _AgentRuntime
from ._approval_inputs import ApprovalInputs
from ._browser_output import (
    browser_thread,
    require_visible_page,
)
from ._client_tools import require_client_tool_store
from ._lifecycle import admission, bind_operation, scoped
from ._recovery import PublicStreamFailure, ReportedFailure, public_stream_errors
from ._reply_events import reply_events, widget_root
from ._request import (
    RequestScope,
    bind_turn,
    current_request,
    failure_stage,
    storage_stage,
)
from ._stream import _close_after_error, _close_stream, _closing_stream
from ._turn_execution import finish_turn, run_turn
from ._turn_stream import pull_turn_events
from .actions import Action
from .agent_input import InputConverter
from .agents import AgentContext, ResponseStreamConverter
from .attachments import (
    AttachmentRecordStore,
    AttachmentService,
    PendingAttachment,
    ReadyAttachment,
    UploadRequest,
)
from .diagnostics import (
    Delivery,
    DiagnosticHandler,
    Operation,
    OutcomeHandler,
    Stage,
    _command_name,
)
from .errors import BaseStreamError, ConflictError, NotFoundError
from .events import (
    ErrorEvent,
    SyncCustomActionResponse,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadStreamEvent,
    ThreadUpdatedEvent,
)
from .execution import (
    EffectReceipt,
    ExecutionStatus,
    OperationBinding,
    OperationReceipt,
)
from .logger import finish_request, log, log_failure
from .models import (
    AssistantMessageItem,
    Attachment,
    AudioInput,
    FeedbackKind,
    Page,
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
    ThreadPatch,
    ThreadStore,
    _require_approval_store,
    require_active_thread,
)
from .turns import (
    ActionPromptTurn,
    ActionResult,
    ApprovalCheckpoint,
    ApprovalTurn,
    ClientToolTurn,
    PreviewWidget,
    ReplaceWidget,
    RetryTurn,
    RunAgent,
    StructuredInputTurn,
    ToolReview,
    Turn,
    TurnOutcome,
    TurnState,
    UserMessageTurn,
    WidgetActionTurn,
    _ExecutionEvent,
    _RunEvent,
)

DEFAULT_PAGE_SIZE = 20


type StreamAction[TContext] = Callable[
    [Turn[TContext]], AsyncIterator[ActionResult] | Awaitable[RunAgent]
]
type UserMessagePreparer[TContext] = Callable[
    [ThreadMetadata, UserMessageItem, TContext], Awaitable[UserMessageItem]
]
type SyncActionHandler[TContext] = Callable[
    [ThreadMetadata, Action[str, Any], WidgetItem | None, TContext],
    Awaitable[ReplaceWidget | PreviewWidget | None],
]


@contextmanager
def _report_operation_errors(
    operation: Stage, *, turn_id: str | None = None
) -> Iterator[None]:
    """Record unexpected failures before returning a reply or opening a stream."""
    try:
        yield
    except (
        ConflictError,
        NotFoundError,
        InvalidRequestError,
        UnsupportedOperationError,
    ):
        raise
    except InvalidOperationError as error:
        request = current_request()
        if request and request.failure(error).stage is Stage.FORMAT_REVIEW:
            log_failure(operation, error, turn_id=turn_id)
        raise
    except Exception as error:
        log_failure(operation, error, turn_id=turn_id)
        if isinstance(error, BaseStreamError):
            # A nested server call may return into a public action or agent tool.
            # Do not let its failure acquire the outer callback's permissions.
            raise ReportedFailure(error) from None
        raise


class StreamingResult(AsyncIterator[ThreadStreamEvent]):
    """A single-owner stream. Accepted turns expose their thread and turn IDs."""

    def __init__(
        self,
        stream: AsyncIterator[ThreadStreamEvent] | OperationReceipt,
        *,
        thread_id: str | None = None,
        turn_id: str | None = None,
        on_close_before_start: Callable[[], Awaitable[object]] | None = None,
    ):
        self._request = current_request() or RequestScope()
        self._owns_request = False
        self._final_state: TurnState | None = None
        if isinstance(stream, OperationReceipt):
            thread_id, turn_id, self._final_state = (
                stream.thread_id,
                stream.turn_id,
                stream.state,
            )
        if turn_id:
            bind_turn(turn_id, self._final_state)
        self.thread_id = thread_id
        self.turn_id = turn_id
        self._stream = stream
        self._on_close_before_start = on_close_before_start
        self._reading = False
        self._closed = False
        self._close_lock = asyncio.Lock()

    @property
    def request_id(self) -> str:
        """Opaque diagnostic reference, including when no turn was admitted."""
        return self._request.request_id

    @property
    def replayed(self) -> bool:
        """True for a read-only operation receipt. Reading yields no events."""
        return isinstance(self._stream, OperationReceipt)

    @property
    def final_state(self) -> TurnState | None:
        """The state returned by turn persistence when the stream ends or closes.

        A replay returns the original turn's state at lookup time.
        Otherwise this is `None` before settlement, when no turn was accepted, when
        its record was deleted, or when storage could not confirm the outcome.
        """
        return self._final_state

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc is None:
            await self.aclose()
        else:
            with self._request.activate():
                await _close_after_error(self, turn_id=self.turn_id)

    async def __anext__(self) -> ThreadStreamEvent:
        if self._closed:
            raise StopAsyncIteration
        if isinstance(self._stream, OperationReceipt):
            self._finish(Delivery.RETURNED)
            raise StopAsyncIteration
        if self._reading:
            raise RuntimeError("A ChatKit stream allows only one active read.")
        self._reading = True
        self._on_close_before_start = None
        try:
            with self._request.activate():
                try:
                    event = await anext(self._stream)
                except StopAsyncIteration:
                    self._finish(Delivery.RETURNED)
                    raise
                except asyncio.CancelledError:
                    self._finish(Delivery.CANCELLED)
                    raise
                except Exception as error:
                    self._record_failure(error)
                    raise
                if isinstance(event, ErrorEvent):
                    self._request.error_event = True
                return event
        finally:
            self._reading = False

    def _finish(self, delivery: Delivery) -> None:
        if self.turn_id is not None:
            self._request.turn_id, self._request.state = self.turn_id, self.final_state
        if self._owns_request:
            finish_request(self._request, delivery)

    def _record_failure(
        self, error: Exception, stage: Stage = Stage.READ_TURN_EVENT
    ) -> None:
        report = log_failure(stage, error, turn_id=self.turn_id)
        self._request.mark_terminal(report)
        self._finish(Delivery.FAILED)

    async def aclose(self) -> None:
        """Close the stream after any active read has exited."""
        with self._request.activate():
            async with self._close_lock:
                if self._reading:
                    raise RuntimeError(
                        "Stop the active ChatKit stream read before closing."
                    )
                try:
                    if not self._closed:
                        self._closed = True
                        try:
                            if not isinstance(self._stream, OperationReceipt):
                                await _close_stream(self._stream)
                        finally:
                            cleanup = self._on_close_before_start
                            self._on_close_before_start = None
                            if cleanup is not None:
                                await cleanup()
                except Exception as error:
                    self._record_failure(error, Stage.CLOSE_INTERRUPTED_STREAM)
                    raise
                finally:
                    self._finish(
                        Delivery.RETURNED if self.replayed else Delivery.CANCELLED
                    )


class Server[TContext = Any]:
    """Run a native agent behind the ChatKit browser protocol."""

    def __init__(
        self,
        agent: Agent[AgentContext[TContext]],
        *,
        store: ThreadStore[TContext],
        run_config: RunConfig | None = None,
        rate_limit_retry_budget_seconds: float | None = None,
        delivery: Literal["streaming", "reviewed_text"] = "streaming",
        memory: Literal["local", "responses"] = "local",
        max_exchanges: int | None = None,
        input_converter: Callable[[TContext], InputConverter] | None = None,
        stream_converter: ResponseStreamConverter | None = None,
        client_tool_continuation: Literal["local", "responses"] = "local",
        allow_cancel: bool = True,
        on_diagnostic: DiagnosticHandler | None = None,
        on_request_finished: OutcomeHandler | None = None,
        on_turn_finished: Callable[[Turn[TContext], TurnOutcome], Awaitable[None]]
        | None = None,
        prepare_user_message: UserMessagePreparer[TContext] | None = None,
        stream_actions: Mapping[str, StreamAction[TContext]] | None = None,
        sync_actions: Mapping[str, SyncActionHandler[TContext]] | None = None,
        feedback: Callable[[str, list[str], FeedbackKind, TContext], Awaitable[None]]
        | None = None,
        transcriber: Callable[[AudioInput, TContext], Awaitable[TranscriptionResult]]
        | None = None,
        attachments: AttachmentService[TContext] | None = None,
    ):
        """Configure model execution, thread storage and application capabilities.

        The agent owns inference and tools. The store owns the authorized thread,
        its private model history and durable continuations. A user-message
        preparer can decline input before acceptance or inference.
        Set rate_limit_retry_budget_seconds to bound OpenAI HTTP 429 retry
        waits within one agent run. It does not time out an active request.
        """
        self._runtime = _AgentRuntime(
            agent=agent,
            run_config=run_config,
            rate_limit_retry_budget_seconds=rate_limit_retry_budget_seconds,
            delivery=delivery,
            memory=memory,
            max_exchanges=max_exchanges,
            input_converter=input_converter,
            stream_converter=stream_converter
            if stream_converter is not None
            else ResponseStreamConverter(),
            client_tool_continuation=client_tool_continuation,
        )
        self._allow_cancel = allow_cancel
        for name, callback in (
            ("on_diagnostic", on_diagnostic),
            ("on_request_finished", on_request_finished),
        ):
            if callback is not None and (
                not callable(callback)
                or iscoroutinefunction(callback)
                or iscoroutinefunction(type(callback).__call__)
            ):
                raise ConfigurationError(
                    f"{name} must be synchronous. Enqueue slow work in the application."
                )
        self._request_owner = object()
        self._on_diagnostic = on_diagnostic
        self._on_request_finished = on_request_finished
        self._on_turn_finished = on_turn_finished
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
            raise UnsupportedOperationError.public("Attachments are unavailable.")
        return self._attachments, self.store

    @scoped(Operation.ATTACHMENT_REGISTER)
    async def register_uploaded_attachment(
        self, attachment: Attachment, context: TContext
    ) -> Attachment:
        """Register verified bytes after an app-owned direct upload."""
        with _report_operation_errors(Stage.REGISTER_UPLOADED_ATTACHMENT):
            service, records = self._require_attachments()
            attachment = attachment.model_copy(
                update={"upload_descriptor": None, "thread_id": None}
            )
            with failure_stage(Stage.VERIFY_UPLOAD):
                reference = await service.files.verify_upload(attachment, context)
            if not reference:
                raise ConflictError("The attachment upload is not complete.")
            with failure_stage(Stage.CREATE_ATTACHMENT_RECORD):
                await records.create_attachment_record(
                    ReadyAttachment(attachment=attachment, file_reference=reference),
                    context,
                )
            return attachment

    def _run_agent(self, turn: Turn[TContext]) -> AsyncIterator[_RunEvent]:
        return self._runtime.respond(self.store, turn)

    async def _action_events(self, turn: Turn[TContext]) -> AsyncIterator[_RunEvent]:
        assert isinstance(turn.input, WidgetActionTurn)
        handler = self._stream_actions[turn.input.action.type]
        with failure_stage(Stage.STREAM_WIDGET_ACTION), public_stream_errors():
            actions = handler(turn)

        if isinstance(actions, Awaitable):
            with failure_stage(Stage.STREAM_WIDGET_ACTION), public_stream_errors():
                command = await actions
                if not isinstance(command, RunAgent):
                    raise TypeError("An async action must return RunAgent.")
            # No application generator may remain suspended across an SDK pause.
            for update in command.before:
                yield update
            prompt = Turn(
                turn.thread,
                ActionPromptTurn(command.text),
                turn.context,
                turn.id,
            )
            async with _closing_stream(self._run_agent(prompt)) as output:
                async for event in output:
                    yield event
            return

        async with _closing_stream(actions) as results:
            while True:
                with failure_stage(Stage.STREAM_WIDGET_ACTION), public_stream_errors():
                    try:
                        result = await anext(results)
                    except StopAsyncIteration:
                        break
                    if not isinstance(result, ActionResult):
                        raise TypeError(
                            "Yield an ActionResult or return RunAgent from an async function."
                        )
                yield result

    async def _response_events(
        self, turn: Turn[TContext]
    ) -> AsyncIterator[_ExecutionEvent]:
        handler = (
            self._action_events
            if isinstance(turn.input, WidgetActionTurn)
            else self._run_agent
        )
        thread_id = turn.thread.id
        changed = asyncio.Event()
        active = self._local_responses.setdefault(thread_id, set())
        active.add(changed)

        async def require_current() -> None:
            with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
                await self.store.require_current_turn(thread_id, turn.id, turn.context)

        try:
            changed.set()
            async with _closing_stream(
                pull_turn_events(
                    lambda: reply_events(handler(turn), self.store, turn),
                    changed,
                    require_current,
                    turn_id=turn.id,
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

    def _verify_approval_checkpoint(
        self,
        checkpoint: ApprovalCheckpoint,
        turn_id: str,
        decisions: Mapping[str, bool] | None = None,
    ) -> None:
        with _report_operation_errors(Stage.VERIFY_CHECKPOINT, turn_id=turn_id):
            ApprovalInputs.capture(
                self._runtime.agent, self._runtime.run_config
            ).verify_checkpoint(checkpoint, decisions)

    @scoped(Operation.EXECUTION_STATUS)
    async def execution_status(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionStatus:
        """Inspect one attempt, including after restart or supersession."""
        with _report_operation_errors(Stage.RECONCILE_TURN, turn_id=turn_id):
            return await self.store.execution_status(thread_id, turn_id, context)

    @scoped(Operation.RESOLVE_EFFECT)
    async def resolve_effect(
        self,
        thread_id: str,
        turn_id: str,
        effect_id: str,
        context: TContext,
        *,
        applied: bool,
    ) -> EffectReceipt:
        """Record an independently verified destination result. Never repeat the action."""
        with _report_operation_errors(Stage.RESOLVE_EFFECT, turn_id=turn_id):
            return await self.store.resolve_effect(
                thread_id, turn_id, effect_id, context, applied=applied
            )

    @scoped(Operation.INTERRUPT_EXECUTION)
    async def interrupt_execution(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> ExecutionStatus:
        """Retire a confirmed lost worker. Never rerun its tools or claim a wait.

        Restrict this operation to authorized recovery code. Independently
        verify external actions before initiating replacement work.
        """
        with _report_operation_errors(Stage.INTERRUPT_EXECUTION, turn_id=turn_id):
            status = await self.store.interrupt_execution(thread_id, turn_id, context)
        self._notify_local_responses(thread_id)
        return status

    @scoped(Operation.REVIEW_LIST)
    async def pending_reviews(
        self,
        thread_id: str,
        approval_turn_id: str,
        context: TContext,
        *,
        summarize: Callable[[ToolReview], str],
    ) -> dict[str, str]:
        """Return application summaries keyed by pending Turnspan review ID.

        Authorize the reviewer before calling this server-only method. The
        synchronous formatter receives private call details and must return
        nonempty text safe for that reviewer. Reading never claims the turn.
        A missing or ambiguous local tool raises ApprovalError before formatting.
        """
        store = _require_approval_store(self.store)
        with _report_operation_errors(Stage.LOAD_PENDING_CHECKPOINT):
            checkpoint = await store.load_pending_checkpoint(
                thread_id, approval_turn_id, context
            )
        self._verify_approval_checkpoint(checkpoint, approval_turn_id)
        with _report_operation_errors(
            Stage.VERIFY_CHECKPOINT, turn_id=approval_turn_id
        ):
            return await summarize_pending_reviews(
                self._runtime.agent, checkpoint, summarize
            )

    @scoped(Operation.APPROVE)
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
        `pending_reviews`. Retrying the same decisions returns the same successor.
        Approving any call requires the pending local tools to be available.
        Rejecting every call still requires a verified input policy.
        """
        store = _require_approval_store(self.store)
        review = MappingProxyType(dict(decisions))
        with _report_operation_errors(Stage.LOAD_PENDING_CHECKPOINT):
            try:
                expected = await store.load_pending_checkpoint(
                    thread_id, approval_turn_id, context
                )
            except ConflictError:
                # An earlier attempt may have committed and lost its response.
                # In this case the store may only return an existing receipt.
                expected = None
        if expected is not None:
            self._verify_approval_checkpoint(expected, approval_turn_id, review)
        next_turn_id = uuid4().hex
        async with admission(
            store, thread_id, next_turn_id, context, Stage.CLAIM_APPROVAL
        ):
            receipt = await store.claim_approval(
                thread_id,
                approval_turn_id,
                review,
                context,
                next_turn_id=next_turn_id,
                expected_checkpoint=expected,
            )
        # An identical replay returns the original successor, not our proposed ID.
        bind_turn(receipt.turn_id, receipt.state)
        self._notify_local_responses(thread_id)
        return receipt

    @scoped(Operation.CONTINUE_APPROVAL)
    async def continue_approval(
        self, thread_id: str, turn_id: str, context: TContext
    ) -> StreamingResult:
        """Open an accepted approval successor in the caller's thread scope.

        Tool checks run on open and before the first read claims the turn.
        Restore missing registrations and retry with the same accepted turn ID.
        """
        store = _require_approval_store(self.store)
        with _report_operation_errors(Stage.LOAD_ACCEPTED_APPROVAL):
            thread = await self._load_active_thread(thread_id, context)
            approval = await store.load_accepted_approval(thread_id, turn_id, context)
        self._verify_approval_checkpoint(
            approval.checkpoint, turn_id, approval.decisions
        )
        with _report_operation_errors(Stage.VALIDATE_POLICY, turn_id=turn_id):
            self._runtime.validate_delivery(approval.checkpoint.delivery)
        return self._respond_to_turn(Turn(thread, approval, context, turn_id))

    @scoped(Operation.RESUME_APPROVAL)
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

    @scoped(Operation.THREAD_UPDATE)
    async def update_thread(
        self, turn: Turn[TContext], patch: ThreadPatch
    ) -> ThreadUpdatedEvent:
        """Apply the active turn's patch and return its browser event."""
        with storage_stage(Stage.PATCH_THREAD):
            updated = await self.store.patch_thread(
                turn.thread.id, patch, turn.context, turn_id=turn.id
            )
        return ThreadUpdatedEvent(thread=browser_thread(updated))

    async def _save_cancelled_turn(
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

    @scoped(Operation.REQUEST)
    async def process(
        self, request: ChatKitReq, context: TContext
    ) -> StreamingResult | BrowserReply:
        """Process a validated request. Resolve streaming inputs before returning."""
        return await self.execute(to_operation(request), context)

    @scoped(Operation.REQUEST)
    async def execute(
        self,
        operation: operations.Operation,
        context: TContext,
        *,
        operation_key: str | None = None,
    ) -> StreamingResult | BrowserReply:
        """Execute a typed conversation operation.

        Supply one opaque key per logical thread creation, message or streaming
        widget action. Reuse that key only for the same caller and payload.
        A duplicate gets a read-only StreamingResult with replayed=True.
        """
        scope = current_request()
        if scope is not None and scope.operation is Operation.REQUEST:
            scope.operation = _command_name(operation)
        with _report_operation_errors(Stage.EXECUTE):
            binding = None
            if operation_key is not None:
                if not isinstance(
                    operation,
                    (
                        operations.CreateThread,
                        operations.AddUserMessage,
                        operations.StreamWidgetAction,
                    ),
                ):
                    raise InvalidOperationError(
                        "This operation does not accept an operation key."
                    )
                binding = bind_operation(operation, operation_key)
                # Keep the same input even if the caller mutates the command
                # while SQLite or a preparation hook is awaiting another task.
                operation = operation.model_copy(deep=True)
                with failure_stage(Stage.LOAD_OPERATION):
                    prior = await self.store.load_operation(binding, context)
                if prior is not None:
                    return StreamingResult(prior)
            if not operations.is_streaming_operation(operation):
                return await self._process_non_streaming(operation, context)
            try:
                return await self._prepare_streaming(operation, context, binding)
            except PublicStreamFailure as error:
                event = error.event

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
                with failure_stage(Stage.LOAD_THREADS):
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
            case operations.RecordFeedback(
                thread_id=thread_id, item_ids=ids, kind=kind
            ):
                if self._feedback is not None:
                    item_ids = tuple(ids)
                    with failure_stage(Stage.REQUIRE_FEEDBACK_TARGETS):
                        await self.store.require_feedback_targets(
                            thread_id, item_ids, context
                        )
                    with failure_stage(Stage.RECORD_FEEDBACK):
                        await self._feedback(thread_id, list(item_ids), kind, context)
                return EmptyResult()
            case operations.PrepareAttachmentUpload():
                service, records = self._require_attachments()
                if service.prepare_upload is None:
                    raise UnsupportedOperationError.public(
                        "Two-phase attachment uploads are unavailable."
                    )
                with failure_stage(Stage.PREPARE_UPLOAD):
                    prepared = await service.prepare_upload(
                        UploadRequest(request.name, request.size, request.mime_type),
                        context,
                    )
                attachment = prepared.attachment.model_copy(
                    update={"upload_descriptor": None, "thread_id": None}
                )
                with failure_stage(Stage.CREATE_ATTACHMENT_RECORD):
                    await records.create_attachment_record(
                        PendingAttachment(attachment=attachment), context
                    )
                return attachment.model_copy(
                    update={"upload_descriptor": prepared.target}
                )
            case operations.DeleteAttachment():
                service, records = self._require_attachments()
                with failure_stage(Stage.CLAIM_DELETION):
                    claim = await records.begin_attachment_deletion(
                        request.attachment_id, context=context
                    )
                with failure_stage(Stage.DELETE_FILE):
                    await service.files.delete_attachment(
                        claim.attachment.id, context=context
                    )
                with failure_stage(Stage.FINALIZE_DELETION):
                    await records.finish_attachment_deletion(
                        claim.attachment.id, claim.claim_id, context=context
                    )
                return EmptyResult()
            case operations.TranscribeAudio():
                if self._transcriber is None:
                    raise UnsupportedOperationError.public(
                        "Transcription is unavailable."
                    )
                audio_bytes = await asyncio.to_thread(request._decode_audio)
                with failure_stage(Stage.TRANSCRIBE_AUDIO):
                    return await self._transcriber(
                        AudioInput(data=audio_bytes, mime_type=request.mime_type),
                        context,
                    )
            case operations.ListThreadItems():
                with failure_stage(Stage.LOAD_THREAD_ITEMS):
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
                with failure_stage(Stage.PATCH_THREAD):
                    updated = await self.store.patch_thread(
                        request.thread_id,
                        {"title": request.title},
                        context,
                        require_active=True,
                    )
                return browser_thread(updated)
            case operations.DeleteThread():
                with failure_stage(Stage.DELETE_THREAD):
                    await self.store.delete_thread(request.thread_id, context=context)
                self._notify_local_responses(request.thread_id)
                return EmptyResult()
            case operations.RunWidgetAction():
                return await self._process_sync_custom_action(request, context)
            case _:
                assert_never(request)

    async def _prepare_streaming(
        self,
        request: operations.StreamingOperation,
        context: TContext,
        binding: OperationBinding | None,
    ) -> StreamingResult:
        turn_id = str(uuid4())
        match request:
            case operations.CreateThread():
                with failure_stage(Stage.GENERATE_ID):
                    thread_id = self.store.generate_thread_id(context)
                thread = ThreadMetadata(
                    id=thread_id,
                    created_at=datetime.now(UTC),
                )
                user_message, verified = await self._build_user_message_item(
                    request.input, thread, context
                )
                return await self._accept_user_message(
                    Turn(thread, UserMessageTurn(user_message), context, id=turn_id),
                    create_thread=True,
                    binding=binding,
                    verified_attachments=verified,
                )

            case operations.AddUserMessage():
                thread = await self._load_active_thread(request.thread_id, context)
                user_message, verified = await self._build_user_message_item(
                    request.input, thread, context
                )
                return await self._accept_user_message(
                    Turn(thread, UserMessageTurn(user_message), context, id=turn_id),
                    binding=binding,
                    verified_attachments=verified,
                )

            case operations.ResumeClientTool():
                store = require_client_tool_store(self.store)
                async with admission(
                    store, request.thread_id, turn_id, context, Stage.CLAIM_CLIENT_TOOL
                ):
                    thread, completed, invocation = await store.claim_client_tool(
                        request.thread_id,
                        request.result.item_id,
                        request.result.output,
                        context,
                        next_turn_id=turn_id,
                    )

                if invocation.continuation_turn_id is None:
                    raise ValueError("The store did not return a callback successor.")
                return self._respond_to_turn(
                    Turn(
                        thread,
                        ClientToolTurn(completed, invocation),
                        context,
                        id=invocation.continuation_turn_id,
                    )
                )

            case operations.SubmitForm():
                thread = await self._load_active_thread(request.thread_id, context)
                with failure_stage(Stage.LOAD_ITEM):
                    item = await self.store.load_item(
                        request.thread_id,
                        request.item_id,
                        context=context,
                    )
                if not isinstance(item, StructuredInputItem):
                    raise InvalidOperationError.public(
                        "The requested item does not accept structured input."
                    )

                updated_item = self._apply_structured_input_submission(
                    item,
                    request.input,
                )
                async with admission(
                    self.store, thread.id, turn_id, context, Stage.CLAIM_PENDING_ITEM
                ):
                    successor = await self.store.claim_pending_item(
                        thread.id,
                        item,
                        updated_item,
                        context,
                        next_turn_id=turn_id,
                        submission=request.input,
                    )
                if successor is None:
                    raise ValueError("The store did not return a form successor.")
                return self._respond_to_turn(
                    Turn(
                        thread, StructuredInputTurn(updated_item), context, id=successor
                    )
                )

            case operations.RetryResponse():
                thread_metadata = await self._load_active_thread(
                    request.thread_id, context
                )

                with failure_stage(Stage.LOAD_RETRY_TARGET):
                    target = await self.store.load_retry_target(
                        thread_metadata.id, request.item_id, context
                    )
                if target.message.attachments:
                    self._require_attachments()
                # Resolve references once under the current caller, before any
                # destructive write. Application code never holds the store lock.
                with failure_stage(Stage.CONVERT_INPUT):
                    try:
                        prepared = await self._runtime.converter(context).convert(
                            target.message.model_copy(deep=True)
                        )
                    except NotImplementedError:
                        raise UnsupportedOperationError.public(
                            "This message cannot be retried here. The conversation is unchanged."
                        ) from None
                async with admission(
                    self.store, thread_metadata.id, turn_id, context, Stage.BEGIN_RETRY
                ):
                    await self.store.begin_retry(
                        thread_metadata.id, turn_id, context, target=target
                    )
                return self._respond_to_turn(
                    Turn(
                        thread_metadata,
                        RetryTurn(target.message, prepared),
                        context,
                        id=turn_id,
                    )
                )

            case operations.StreamWidgetAction():
                if request.action.type not in self._stream_actions:
                    raise UnsupportedOperationError.public(
                        "This streaming action is unavailable."
                    )
                thread_metadata = await self._load_active_thread(
                    request.thread_id, context
                )

                sender, revision = await self._load_action_sender(request, context)

                async with admission(
                    self.store, thread_metadata.id, turn_id, context, Stage.BEGIN_TURN
                ):
                    prior = await self.store.begin_turn(
                        thread_metadata.id, turn_id, context, binding=binding
                    )
                if prior is not None:
                    return StreamingResult(prior)
                return self._respond_to_turn(
                    Turn(
                        thread_metadata,
                        WidgetActionTurn(
                            action=request.action, sender=sender, _revision=revision
                        ),
                        context,
                        id=turn_id,
                    )
                )

            case _:
                assert_never(request)

    async def _load_action_sender(
        self, request: operations.ThreadCustomActionParams, context: TContext
    ) -> tuple[WidgetItem | None, str | None]:
        if request.item_id is None:
            return None, None
        with failure_stage(Stage.LOAD_WIDGET_FOR_ACTION):
            return await self.store.load_widget_for_action(
                request.thread_id, request.item_id, context
            )

    async def _process_sync_custom_action(
        self, request: operations.RunWidgetAction, context: TContext
    ) -> SyncCustomActionResponse:
        handler = self._sync_actions.get(request.action.type)
        if handler is None:
            raise UnsupportedOperationError.public(
                "This synchronous action is unavailable."
            )
        thread_metadata = await self._load_active_thread(request.thread_id, context)

        sender, revision = await self._load_action_sender(request, context)
        with failure_stage(Stage.RUN_WIDGET_ACTION):
            result = await handler(
                thread_metadata,
                request.action,
                sender.model_copy(deep=True) if sender else None,
                context,
            )
        if result is None:
            return SyncCustomActionResponse()
        if not isinstance(result, (ReplaceWidget, PreviewWidget)):
            raise TypeError(
                "A sync action must return ReplaceWidget, PreviewWidget or None."
            )
        if (
            sender is None
            or result.item.id != request.item_id
            or result.item.thread_id != request.thread_id
        ):
            raise InvalidOperationError(
                "A widget replacement must target the action sender."
            )
        root = widget_root(result.widget)
        if isinstance(result, PreviewWidget):
            return SyncCustomActionResponse(
                updated_item=sender.model_copy(update={"widget": root})
            )
        with failure_stage(Stage.REPLACE_WIDGET_IF_CURRENT):
            updated, _ = await self.store.replace_widget_if_current(
                request.thread_id, sender.id, root, context, expected_revision=revision
            )
        return SyncCustomActionResponse(updated_item=updated)

    def _apply_structured_input_submission(
        self,
        item: StructuredInputItem,
        submission: StructuredInputSubmission,
    ) -> StructuredInputItem:
        # The store checks pending status or the original receipt in one transaction.
        updated_item = item.model_copy(deep=True)
        questions_by_id = {question.id: question for question in updated_item.inputs}
        submitted_question_ids = set(submission.answers)
        unknown_question_ids = submitted_question_ids.difference(questions_by_id)
        if unknown_question_ids:
            log(
                logging.WARNING,
                "Ignored %d unknown form question IDs",
                len(unknown_question_ids),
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
        binding: OperationBinding | None,
        create_thread: bool = False,
        verified_attachments: tuple[ReadyAttachment, ...] = (),
    ) -> StreamingResult:
        assert isinstance(turn.input, UserMessageTurn)
        item = turn.input.message
        async with admission(
            self.store, turn.thread.id, turn.id, turn.context, Stage.BEGIN_TURN
        ):
            prior = await self.store.begin_turn(
                turn.thread.id,
                turn.id,
                turn.context,
                message=item,
                create_thread=turn.thread if create_thread else None,
                verified_attachments=verified_attachments,
                binding=binding,
            )
        if prior is not None:
            return StreamingResult(prior)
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

        async def read_state() -> TurnState | None:
            try:
                with failure_stage(Stage.RECONCILE_TURN):
                    result._final_state = await self.store.load_turn_state(
                        turn.thread.id, turn.id, turn.context
                    )
            except NotFoundError:
                result._final_state = None
            return result._final_state

        async def close_before_start() -> None:
            if isinstance(
                turn.input, (ApprovalTurn, ClientToolTurn, StructuredInputTurn)
            ):
                # Closing one delivery attempt leaves the receipt available to others.
                await read_state()
            else:
                await settle(TurnOutcome.CANCELLED)

        result = StreamingResult(
            run_turn(
                self,
                turn,
                settle=settle,
                read_state=read_state,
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
            with failure_stage(Stage.RESOLVE_ATTACHMENT):
                for attachment_id in input.attachments:
                    verified.append(
                        await service.resolve(records, attachment_id, context)
                    )
        with failure_stage(Stage.GENERATE_ID):
            item_id = self.store.generate_item_id("message", thread, context)
        item = UserMessageItem(
            id=item_id,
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
        with failure_stage(Stage.PREPARE_USER_MESSAGE), public_stream_errors():
            prepared = (
                await self._prepare_user_message(
                    thread.model_copy(deep=True), item.model_copy(deep=True), context
                )
                if self._prepare_user_message is not None
                else item
            )
            if (prepared.id, prepared.thread_id, prepared.created_at) != identity:
                raise ValueError("prepare_user_message must preserve message identity")
            if [
                attachment.id for attachment in prepared.attachments
            ] != input.attachments:
                raise ValueError(
                    "prepare_user_message must preserve verified attachment IDs"
                )
        return prepared, tuple(verified)

    async def _load_thread(self, thread_id: str, context: TContext) -> ThreadMetadata:
        with failure_stage(Stage.LOAD_THREAD):
            return await self.store.load_thread(thread_id, context=context)

    async def _load_active_thread(
        self, thread_id: str, context: TContext
    ) -> ThreadMetadata:
        return require_active_thread(await self._load_thread(thread_id, context))

    async def _load_thread_with_first_page(
        self, thread_id: str, context: TContext
    ) -> Thread:
        thread_meta = await self._load_thread(thread_id, context)
        with failure_stage(Stage.LOAD_THREAD_ITEMS):
            thread_items = await self.store.load_thread_items(
                thread_id,
                after=None,
                limit=DEFAULT_PAGE_SIZE,
                order="asc",
                context=context,
                include_hidden=False,
            )
        return browser_thread(thread_meta, stored_page=thread_items)
