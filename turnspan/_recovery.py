"""Safe visitor guidance for failures in a running turn."""

from .errors import ConfigurationError, Recovery
from .events import ErrorEvent
from .turns import TurnState


def recovery_for(
    operation: str, error: BaseException, state: TurnState | None = None
) -> Recovery:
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
    Recovery.VERIFY: "We couldn't confirm the result. Check the conversation and any actions before trying again.",
    Recovery.REVIEW: "The response didn't pass review. Check any actions already taken before changing your request.",
    Recovery.CONTACT_SUPPORT: "This service needs attention. Contact support before trying again.",
}


def recovery_event(recovery: Recovery) -> ErrorEvent:
    return ErrorEvent(message=_MESSAGES[recovery], allow_retry=False)
