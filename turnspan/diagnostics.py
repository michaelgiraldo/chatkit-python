"""Versioned, content-free events for host applications."""

from collections.abc import Callable
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Literal

from . import operations
from .errors import FailureCode, Recovery
from .turns import TurnState


def current_request_id() -> str | None:
    """Get the server-generated reference inside a request, stream or callback."""
    from ._request import current_request

    request = current_request()
    return request.request_id if request else None


class Operation(StrEnum):
    """The outer request. Nested calls keep the caller's operation."""

    REQUEST = "request"
    THREAD_READ = "thread.read"
    THREAD_CREATE = "thread.create"
    THREAD_LIST = "thread.list"
    MESSAGE_ADD = "message.add"
    TOOL_RESUME = "tool.resume"
    FORM_SUBMIT = "form.submit"
    RESPONSE_RETRY = "response.retry"
    FEEDBACK_RECORD = "feedback.record"
    ATTACHMENT_DELETE = "attachment.delete"
    ATTACHMENT_PREPARE = "attachment.prepare"
    AUDIO_TRANSCRIBE = "audio.transcribe"
    ITEM_LIST = "item.list"
    THREAD_RENAME = "thread.rename"
    THREAD_DELETE = "thread.delete"
    ACTION_STREAM = "action.stream"
    ACTION_RUN = "action.run"
    ATTACHMENT_REGISTER = "attachment.register"
    RESOLVE_EFFECT = "effect.resolve"
    STEER = "turn.steer"
    EXECUTION_STATUS = "execution.status"
    INTERRUPT_EXECUTION = "execution.interrupt"
    REVIEW_LIST = "review.list"
    APPROVE = "review.approve"
    CONTINUE_APPROVAL = "review.continue"
    RESUME_APPROVAL = "review.resume"
    THREAD_UPDATE = "thread.update"


_COMMANDS = {
    operations.ReadThread: Operation.THREAD_READ,
    operations.CreateThread: Operation.THREAD_CREATE,
    operations.ListThreads: Operation.THREAD_LIST,
    operations.AddUserMessage: Operation.MESSAGE_ADD,
    operations.ResumeClientTool: Operation.TOOL_RESUME,
    operations.SubmitForm: Operation.FORM_SUBMIT,
    operations.RetryResponse: Operation.RESPONSE_RETRY,
    operations.RecordFeedback: Operation.FEEDBACK_RECORD,
    operations.DeleteAttachment: Operation.ATTACHMENT_DELETE,
    operations.PrepareAttachmentUpload: Operation.ATTACHMENT_PREPARE,
    operations.TranscribeAudio: Operation.AUDIO_TRANSCRIBE,
    operations.ListThreadItems: Operation.ITEM_LIST,
    operations.RenameThread: Operation.THREAD_RENAME,
    operations.DeleteThread: Operation.THREAD_DELETE,
    operations.StreamWidgetAction: Operation.ACTION_STREAM,
    operations.RunWidgetAction: Operation.ACTION_RUN,
}


def _command_name(command: operations.Operation) -> Operation:
    return next(name for kind, name in _COMMANDS.items() if isinstance(command, kind))


class Stage(StrEnum):
    """Stable failure site and default code, declared together."""

    code: FailureCode

    def __new__(cls, value: str, code: FailureCode):
        member = str.__new__(cls, value)
        member._value_ = value
        member.code = code
        return member

    EXECUTE = "execute", FailureCode.UNEXPECTED
    PREPARE_USER_MESSAGE = "prepare_user_message", FailureCode.PREPARATION
    CONVERT_INPUT = "convert_input", FailureCode.INPUT
    LOAD_MODEL_HISTORY = "load_model_history", FailureCode.HISTORY
    RUN_AGENT = "run_agent", FailureCode.AGENT
    CANCEL_AGENT_RUN = "cancel_agent_run", FailureCode.CLEANUP
    NORMALIZE_MODEL_EXCHANGE = "normalize_model_exchange", FailureCode.AGENT
    AGENT_MODEL = "agent_model", FailureCode.MODEL
    AGENT_TOOL = "agent_tool", FailureCode.TOOL
    AGENT_INPUT_GUARDRAIL = "agent_input_guardrail", FailureCode.AGENT
    AGENT_OUTPUT_GUARDRAIL = "agent_output_guardrail", FailureCode.AGENT
    AGENT_GUARDRAIL = "agent_guardrail", FailureCode.GUARDRAIL
    COMMIT_MODEL_REPLY = "commit_model_reply", FailureCode.COMMIT
    FINISH_TURN = "finish_turn", FailureCode.SETTLEMENT
    VERIFY_CHECKPOINT = "verify_checkpoint", FailureCode.CHECKPOINT
    FORMAT_REVIEW = "format_review", FailureCode.REVIEW_FORMAT
    VALIDATE_POLICY = "validate_policy", FailureCode.CONFIGURATION
    ON_TURN_FINISHED = "on_turn_finished", FailureCode.OBSERVER
    VERIFY_UPLOAD = "verify_upload", FailureCode.UPLOAD
    REGISTER_UPLOADED_ATTACHMENT = (
        "register_uploaded_attachment",
        FailureCode.ATTACHMENT,
    )
    PREPARE_UPLOAD = "prepare_upload", FailureCode.ATTACHMENT
    RESOLVE_ATTACHMENT = "resolve_attachment", FailureCode.ATTACHMENT
    CLAIM_DELETION = "claim_deletion", FailureCode.ATTACHMENT_CLAIM
    DELETE_FILE = "delete_file", FailureCode.ATTACHMENT_DELETE_FILE
    FINALIZE_DELETION = "finalize_deletion", FailureCode.ATTACHMENT_FINALIZE
    RECORD_FEEDBACK = "record_feedback", FailureCode.FEEDBACK
    RUN_WIDGET_ACTION = "run_widget_action", FailureCode.ACTION
    STREAM_WIDGET_ACTION = "stream_widget_action", FailureCode.ACTION
    TRANSCRIBE_AUDIO = "transcribe_audio", FailureCode.TRANSCRIPTION
    ENCODE_SSE = "encode_sse", FailureCode.TRANSPORT
    ENCODE_MESSAGE = "encode_message", FailureCode.TRANSPORT
    CREATE_STREAM_RESPONSE = "create_stream_response", FailureCode.TRANSPORT
    READ_REQUEST = "read_request", FailureCode.TRANSPORT
    CHATKIT_HTTP_STREAM = "chatkit-http-stream", FailureCode.TRANSPORT
    CHATKIT_HTTP_SEND = "chatkit-http-send", FailureCode.TRANSPORT
    CHATKIT_HTTP_DISCONNECT = "chatkit-http-disconnect", FailureCode.TRANSPORT
    CLOSE_INTERRUPTED_STREAM = "close_interrupted_stream", FailureCode.CLEANUP
    CLOSE_AGENT_STREAM = "close_agent_stream", FailureCode.CLEANUP
    RUN_TURN = "run_turn", FailureCode.STREAM
    READ_TURN_EVENT = "read_turn_event", FailureCode.STREAM
    APPLY_TURN_EVENT = "apply_turn_event", FailureCode.STREAM
    BROWSER_EVENT = "browser_event", FailureCode.STREAM
    LOAD_THREADS = "load_threads", FailureCode.STORAGE
    LOAD_THREAD = "load_thread", FailureCode.STORAGE
    LOAD_THREAD_ITEMS = "load_thread_items", FailureCode.STORAGE
    LOAD_ITEM = "load_item", FailureCode.STORAGE
    DELETE_THREAD = "delete_thread", FailureCode.STORAGE
    LOAD_RETRY_TARGET = "load_retry_target", FailureCode.STORAGE
    LOAD_WIDGET_FOR_ACTION = "load_widget_for_action", FailureCode.STORAGE
    REQUIRE_FEEDBACK_TARGETS = "require_feedback_targets", FailureCode.STORAGE
    CREATE_ATTACHMENT_RECORD = "create_attachment_record", FailureCode.STORAGE
    GENERATE_ID = "generate_id", FailureCode.STORAGE
    LOAD_OPERATION = "load_operation", FailureCode.STORAGE
    BEGIN_TURN = "begin_turn", FailureCode.STORAGE
    BEGIN_RETRY = "begin_retry", FailureCode.STORAGE
    CLAIM_CLIENT_TOOL = "claim_client_tool", FailureCode.STORAGE
    CLAIM_PENDING_ITEM = "claim_pending_item", FailureCode.STORAGE
    REPLACE_WIDGET_IF_CURRENT = "replace_widget_if_current", FailureCode.STORAGE
    PATCH_THREAD = "patch_thread", FailureCode.STORAGE
    START_TURN = "start_turn", FailureCode.STORAGE
    RESERVE_EFFECT = "reserve_effect", FailureCode.STORAGE
    RESOLVE_EFFECT = "resolve_effect", FailureCode.STORAGE
    INTERRUPT_EXECUTION = "interrupt_execution", FailureCode.STORAGE
    RECONCILE_TURN = "reconcile_turn", FailureCode.STORAGE
    STEER = "steer", FailureCode.STORAGE
    CHECK_TURN_OWNERSHIP = "check_turn_ownership", FailureCode.STORAGE
    LOAD_PENDING_CHECKPOINT = "load_pending_checkpoint", FailureCode.STORAGE
    PAUSE_FOR_APPROVAL = "pause_for_approval", FailureCode.STORAGE
    CLAIM_APPROVAL = "claim_approval", FailureCode.STORAGE
    LOAD_ACCEPTED_APPROVAL = "load_accepted_approval", FailureCode.STORAGE
    REGISTER_CLIENT_TOOL_CALL = "register_client_tool_call", FailureCode.STORAGE
    CANCEL_CLIENT_TOOL_CALL = "cancel_client_tool_call", FailureCode.STORAGE
    ADD_THREAD_ITEM = "add_thread_item", FailureCode.STORAGE
    SAVE_ITEM = "save_item", FailureCode.STORAGE
    DELETE_THREAD_ITEM = "delete_thread_item", FailureCode.STORAGE
    STAGE_MODEL_EXCHANGE = "stage_model_exchange", FailureCode.STORAGE
    SETTLE_CANCELLED_SQLITE_WORK = "settle_cancelled_sqlite_work", FailureCode.STORAGE
    SAVE_CANCELLED_TURN = "save_cancelled_turn", FailureCode.STORAGE
    RETRACT_AGENT_OUTPUT = "retract_agent_output", FailureCode.STORAGE


class Outcome(StrEnum):
    """What Turnspan could confirm at the reporting boundary."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REJECTED = "rejected"
    UNCONFIRMED = "unconfirmed"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"


class Delivery(StrEnum):
    """How far the reply progressed, independently of persisted turn state."""

    RETURNED = "returned"
    PREPARED = "prepared"
    SENT = "sent"
    DISCONNECTED = "disconnected"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Record:
    schema_version: Literal[2] = field(default=2, init=False)
    request_id: str | None
    operation: Operation
    turn_id: str | None
    execution_id: str | None = None
    revision: int | None = None
    state: TurnState | None
    elapsed_ms: int | None
    outcome: Outcome

    def to_dict(self) -> dict[str, str | int | bool | None]:
        """Return a new mapping of JSON primitives, suitable for structured logs."""

        def scalar(value):
            return value.value if isinstance(value, StrEnum) else value

        return {f.name: scalar(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostic(_Record):
    """One failure. State is a snapshot at the time of failure, if confirmed."""

    event: Literal["operation.failed"] = field(default="operation.failed", init=False)
    failure_id: str
    parent_failure_id: str | None
    stage: Stage
    code: FailureCode
    exception_type: str
    severity: Literal["warning", "error"]
    recovery: Recovery
    retry_safe: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestOutcome(_Record):
    """One completion at the Python or HTTP boundary, including expected exits."""

    event: Literal["request.finished"] = field(default="request.finished", init=False)
    request_id: str
    elapsed_ms: int
    failure_id: str | None
    delivery: Delivery
    http_status: int | None
    reused_tool_call_id_count: int = 0
    model_responses: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


type DiagnosticHandler = Callable[[Diagnostic], None]
type OutcomeHandler = Callable[[RequestOutcome], None]
