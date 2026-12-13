"""Safe visitor guidance for failures in a running turn."""

from collections.abc import Iterator
from contextlib import contextmanager

from ._request import current_request, share_identity
from .diagnostics import Diagnostic, Outcome, Stage
from .errors import (
    ConfigurationError,
    CustomStreamError,
    Recovery,
    StreamError,
    TurnspanError,
)
from .events import ErrorEvent
from .turns import TurnState


class ReportedFailure(TurnspanError):
    """A private operation failure already reported in its request scope."""

    def __init__(self, error: BaseException):
        super().__init__("The operation could not be confirmed.")
        share_identity(error, self)


class PublicStreamFailure(Exception):
    """A browser error explicitly raised at an application output boundary."""

    def __init__(self, error: CustomStreamError | StreamError):
        super().__init__("Application requested a stream error.")
        if isinstance(error, CustomStreamError):
            self.event = ErrorEvent(
                message=error.message, allow_retry=error.allow_retry
            )
        else:
            self.event = ErrorEvent(code=error.code, allow_retry=error.allow_retry)


@contextmanager
def public_stream_errors() -> Iterator[None]:
    """Allow public copy and retry only while invoking the designated hook."""
    try:
        yield
    except (CustomStreamError, StreamError) as error:
        raise PublicStreamFailure(error) from None


def recovery_for(
    operation: Stage, error: BaseException, state: TurnState | None = None
) -> Recovery:
    if operation is Stage.ON_TURN_FINISHED:
        return Recovery.REPAIR_OBSERVER
    if state in (TurnState.COMPLETED, TurnState.WAITING):
        return Recovery.RELOAD
    if operation is Stage.AGENT_GUARDRAIL:
        return Recovery.REVIEW
    if isinstance(error, ConfigurationError) or operation is Stage.VALIDATE_POLICY:
        return Recovery.CONTACT_SUPPORT
    # Even a rolled-back database transaction cannot undo an external tool.
    return Recovery.VERIFY


_MESSAGES = {
    Recovery.RELOAD: "The conversation was saved. Reload it to see the latest update.",
    Recovery.VERIFY: "We couldn't confirm the result. Reload the conversation. Check any actions before trying again.",
    Recovery.REVIEW: "The response didn't pass review. Check any actions already taken before changing your request.",
    Recovery.CONTACT_SUPPORT: "This service needs attention. Contact support before trying again.",
}


def failure_outcome(stage: Stage, state: TurnState | None) -> Outcome:
    if stage is Stage.AGENT_GUARDRAIL:
        return Outcome.REJECTED
    if state in (TurnState.COMPLETED, TurnState.WAITING):
        return Outcome.SUCCEEDED
    if stage in {
        Stage.PREPARE_USER_MESSAGE,
        Stage.CONVERT_INPUT,
        Stage.VALIDATE_POLICY,
        Stage.LOAD_MODEL_HISTORY,
        Stage.LOAD_THREADS,
        Stage.LOAD_THREAD,
        Stage.LOAD_THREAD_ITEMS,
        Stage.LOAD_ITEM,
        Stage.FORMAT_REVIEW,
        Stage.VERIFY_CHECKPOINT,
        Stage.READ_REQUEST,
    }:
        return Outcome.FAILED
    # A missing acknowledgement never proves that a write or external action failed.
    return Outcome.UNCONFIRMED


def recovery_message(report: Diagnostic) -> str:
    recovery = report.recovery
    message = _MESSAGES[recovery]
    request = current_request()
    if request is not None:
        request.mark_terminal(report)
        return f"{message} Reference {request.request_id}"
    return message


def recovery_event(report: Diagnostic) -> ErrorEvent:
    return ErrorEvent(message=recovery_message(report), allow_retry=False)
