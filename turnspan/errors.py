from abc import ABC
from enum import StrEnum
from typing import ClassVar, Self

from pydantic import ValidationError


class FailureCode(StrEnum):
    """Stable Python and diagnostic reasons. These do not extend the ChatKit protocol."""

    UNEXPECTED = "internal.unexpected"
    CONFIGURATION = "config.invalid"
    INVALID_REQUEST = "request.invalid"
    INVALID_OPERATION = "request.invalid_operation"
    UNSUPPORTED = "request.unsupported"
    STORAGE = "storage.failed"
    NOT_FOUND = "storage.not_found"
    CONFLICT = "storage.conflict"
    SUPERSEDED = "turn.superseded"
    APPROVAL = "approval.invalid"
    STREAM = "stream.failed"
    INPUT = "input.conversion_failed"
    PREPARATION = "input.preparation_failed"
    HISTORY = "storage.history_load_failed"
    AGENT = "agent.execution_failed"
    MODEL = "agent.model_failed"
    TOOL = "agent.tool_failed"
    ATTACHMENT_CLAIM = "attachment.claim_failed"
    ATTACHMENT_DELETE_FILE = "attachment.delete_file_failed"
    ATTACHMENT_FINALIZE = "attachment.finalize_failed"
    ATTACHMENT = "attachment.failed"
    ACTION = "action.failed"
    FEEDBACK = "feedback.failed"
    TRANSCRIPTION = "audio.transcription_failed"
    CLEANUP = "cleanup.failed"
    GUARDRAIL = "agent.guardrail_rejected"
    COMMIT = "storage.reply_commit_unconfirmed"
    SETTLEMENT = "storage.settlement_failed"
    CHECKPOINT = "approval.checkpoint_invalid"
    REVIEW_FORMAT = "approval.format_failed"
    OBSERVER = "observer.failed"
    TRANSPORT = "transport.failed"
    UPLOAD = "attachment.verification_failed"


class TurnspanError(Exception):
    """Base for Turnspan domain failures. Exception text is private by default."""

    reason: ClassVar[FailureCode] = FailureCode.UNEXPECTED


class ConfigurationError(TurnspanError, ValueError):
    """An incompatible server, store or agent configuration."""

    reason = FailureCode.CONFIGURATION


class ApprovalError(TurnspanError, ValueError):
    """An invalid tool checkpoint, binding or decision."""

    reason = FailureCode.APPROVAL


class StorageError(TurnspanError):
    """A failure of the conversation store contract."""

    reason = FailureCode.STORAGE


class NotFoundError(StorageError):
    """The caller cannot access the requested resource."""

    reason = FailureCode.NOT_FOUND


class ConflictError(StorageError):
    """The stored state no longer permits the requested operation."""

    reason = FailureCode.CONFLICT


class ThreadInactiveError(ConflictError):
    """A locked or closed thread cannot accept or start new work."""


class TurnSupersededError(ConflictError):
    """This turn lost ownership or no longer has authority to execute."""

    reason = FailureCode.SUPERSEDED


class RequestError(TurnspanError):
    """A rejected request. Only explicitly public messages can reach HTTP clients."""

    public_message: str | None = None


class InvalidRequestError(RequestError, ValueError):
    """The request body could not be parsed as a ChatKit operation."""

    reason = FailureCode.INVALID_REQUEST

    def __init__(self, validation_error: ValidationError):
        super().__init__("Invalid ChatKit request body")
        self.validation_error = validation_error


class _OperationError(RequestError):
    @classmethod
    def public(cls, message: str) -> Self:
        """Opt in to a visitor-facing message with no exception or input details."""
        error = cls(message)
        error.public_message = message
        return error


class InvalidOperationError(_OperationError, ValueError):
    """The validated request cannot be applied to the target resource."""

    reason = FailureCode.INVALID_OPERATION


class UnsupportedOperationError(_OperationError, RuntimeError):
    """The requested capability has not been configured on the server."""

    reason = FailureCode.UNSUPPORTED


# Not a closed enum, new error codes can and will be added as needed
class ErrorCode(StrEnum):
    STREAM_ERROR = "stream.error"


class Recovery(StrEnum):
    """Safe next step for an operator or visitor after an unexpected failure."""

    RELOAD = "reload"
    VERIFY = "verify"
    REVIEW = "review"
    CONTACT_SUPPORT = "contact_support"
    REPAIR_OBSERVER = "repair_observer"


class BaseStreamError(ABC, TurnspanError):
    reason = FailureCode.STREAM
    allow_retry: bool


class StreamError(BaseStreamError):
    """
    Error with a specific error code that maps to a localized user-facing
    error message.
    """

    code: ErrorCode

    def __init__(
        self,
        code: ErrorCode,
        *,
        allow_retry: bool = False,
    ):
        self.code = code
        self.allow_retry = allow_retry


class CustomStreamError(BaseStreamError):
    """
    Error with a custom user-facing error message. The message should be
    localized as needed before raising the error.
    """

    message: str
    """The user-facing error message to display."""

    def __init__(
        self,
        message: str,
        *,
        allow_retry: bool = False,
    ):
        self.message = message
        self.allow_retry = allow_retry
