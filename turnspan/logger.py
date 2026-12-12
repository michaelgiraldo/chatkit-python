"""Best-effort diagnostics. Reporting must never determine turn state."""

import asyncio
import logging
from contextvars import ContextVar
from time import monotonic

from ._recovery import ReportedFailure, recovery_for
from ._request import current_request
from .diagnostics import Diagnostic
from .errors import FailureCode, TurnspanError
from .turns import TurnState

logger = logging.getLogger("turnspan")
_reporting = ContextVar("turnspan_reporting", default=False)

_CODES = {
    "prepare_user_message": FailureCode.PREPARATION,
    "convert_input": FailureCode.INPUT,
    "load_model_history": FailureCode.HISTORY,
    "run_agent": FailureCode.AGENT,
    "agent_guardrail": FailureCode.GUARDRAIL,
    "commit_model_reply": FailureCode.COMMIT,
    "finish_turn": FailureCode.SETTLEMENT,
    "verify_checkpoint": FailureCode.CHECKPOINT,
    "format_review": FailureCode.REVIEW_FORMAT,
    "validate_policy": FailureCode.CONFIGURATION,
    "on_turn_finished": FailureCode.OBSERVER,
    "verify_upload": FailureCode.UPLOAD,
    "encode_sse": FailureCode.TRANSPORT,
    "create_stream_response": FailureCode.TRANSPORT,
    "read_request": FailureCode.TRANSPORT,
    "chatkit-http-stream": FailureCode.TRANSPORT,
    "chatkit-http-send": FailureCode.TRANSPORT,
    "chatkit-http-disconnect": FailureCode.TRANSPORT,
    "load_threads": FailureCode.STORAGE,
    "generate_id": FailureCode.STORAGE,
    "begin_turn": FailureCode.STORAGE,
    "begin_retry": FailureCode.STORAGE,
    "claim_client_tool": FailureCode.STORAGE,
    "claim_pending_item": FailureCode.STORAGE,
    "replace_widget_if_current": FailureCode.STORAGE,
    "patch_thread": FailureCode.STORAGE,
    "start_turn": FailureCode.STORAGE,
    "reconcile_turn": FailureCode.STORAGE,
    "check_turn_ownership": FailureCode.STORAGE,
    "load_pending_checkpoint": FailureCode.STORAGE,
    "pause_for_approval": FailureCode.STORAGE,
    "claim_approval": FailureCode.STORAGE,
    "load_accepted_approval": FailureCode.STORAGE,
    "register_client_tool_call": FailureCode.STORAGE,
    "cancel_client_tool_call": FailureCode.STORAGE,
    "add_thread_item": FailureCode.STORAGE,
    "save_item": FailureCode.STORAGE,
    "stage_model_exchange": FailureCode.STORAGE,
    "settle_cancelled_sqlite_work": FailureCode.STORAGE,
}


def _classify(operation: str, error: BaseException) -> FailureCode:
    if operation in _CODES:
        return _CODES[operation]
    if operation.endswith(".encode"):
        return FailureCode.TRANSPORT
    if isinstance(error, TurnspanError) and isinstance(type(error).reason, FailureCode):
        return type(error).reason
    return FailureCode.UNEXPECTED


def log(
    level: int, message: str, *args: object, extra: dict[str, object] | None = None
) -> None:
    """Never let a synchronous application handler replace a request outcome."""
    try:
        logger.log(level, message, *args, extra=extra)
    except Exception, asyncio.CancelledError:
        # Reporting this failure through the same handler would recurse.
        pass


def log_failure(
    operation: str,
    error: BaseException,
    *,
    turn_id: str | None = None,
    level: int = logging.ERROR,
    state: TurnState | None = None,
) -> None:
    """Send the same safe fields to independent logging and application sinks."""
    if _reporting.get():
        return
    request = current_request()
    if request:
        if (
            isinstance(error, ReportedFailure)
            and error.request_id == request.request_id
        ):
            return
        operation = request.stage_for(error) or operation
    diagnostic = Diagnostic(
        operation=operation,
        code=_classify(operation, error),
        request_id=request.request_id if request else None,
        turn_id=turn_id,
        exception_type=type(error).__name__,
        recovery=recovery_for(operation, error, state),
        state=state,
        elapsed_ms=int((monotonic() - request.started_at) * 1000) if request else None,
    )
    with _reporting.set(True):
        log(
            level,
            "%s failed (%s)",
            operation,
            diagnostic.exception_type,
            extra={
                "turnspan_operation": operation,
                "turnspan_request_id": diagnostic.request_id,
                "turnspan_error_type": diagnostic.exception_type,
                "turnspan_turn_id": turn_id,
                "turnspan_state": state,
                "turnspan_code": diagnostic.code,
                "turnspan_recovery": diagnostic.recovery,
                "turnspan_elapsed_ms": diagnostic.elapsed_ms,
            },
        )
        if request and request.observer is not None:
            try:
                request.observer(diagnostic)
            except Exception, asyncio.CancelledError:
                # Avoid recursive reporting or leaking details of a failed sink.
                log(logging.WARNING, "Turnspan diagnostic observer failed")
