"""Safe visitor guidance for failures in a running turn."""

from collections.abc import Iterator
from contextlib import contextmanager

from ._request import current_request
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

    def __init__(self):
        super().__init__("The operation could not be confirmed.")
        request = current_request()
        self.request_id = request.request_id if request else None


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
    operation: str, error: BaseException, state: TurnState | None = None
) -> Recovery:
    if operation == "on_turn_finished":
        return Recovery.REPAIR_OBSERVER
    if state in (TurnState.COMPLETED, TurnState.WAITING):
        return Recovery.RELOAD
    if operation == "agent_guardrail":
        return Recovery.REVIEW
    if isinstance(error, ConfigurationError) or operation == "validate_policy":
        return Recovery.CONTACT_SUPPORT
    # Even a rolled-back database transaction cannot undo an external tool.
    return Recovery.VERIFY


_MESSAGES = {
    Recovery.RELOAD: "The conversation was saved. Reload it to see the latest update.",
    Recovery.VERIFY: "We couldn't confirm the result. Reload the conversation. Check any actions before trying again.",
    Recovery.REVIEW: "The response didn't pass review. Check any actions already taken before changing your request.",
    Recovery.CONTACT_SUPPORT: "This service needs attention. Contact support before trying again.",
}


def recovery_message(recovery: Recovery) -> str:
    message = _MESSAGES[recovery]
    request = current_request()
    if request is not None:
        return f"{message} Reference {request.request_id}"
    return message


def recovery_event(recovery: Recovery) -> ErrorEvent:
    return ErrorEvent(message=recovery_message(recovery), allow_retry=False)
