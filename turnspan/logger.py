"""Best-effort diagnostics. Reporting must never determine turn state."""

import asyncio
import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import Literal

from ._recovery import failure_outcome, recovery_for
from ._request import Failure, RequestScope, current_request
from .diagnostics import (
    Delivery,
    Diagnostic,
    Operation,
    Outcome,
    RequestOutcome,
    Stage,
)
from .errors import FailureCode, TurnspanError
from .turns import TurnState

logger = logging.getLogger("turnspan")
_reporting = ContextVar("turnspan_reporting", default=False)


def log(
    level: int, message: str, *args: object, extra: dict[str, object] | None = None
) -> None:
    """Never let a synchronous application handler replace a request outcome."""
    try:
        logger.log(level, message, *args, extra=extra)
    except Exception, asyncio.CancelledError:
        # Reporting this failure through the same handler would recurse.
        pass


def _publish[T: (Diagnostic, RequestOutcome)](
    event: T,
    handler: Callable[[T], None] | None,
    level: int,
) -> None:
    if _reporting.get():
        return
    with _reporting.set(True):
        extra: dict[str, object] = {
            f"turnspan_{key}": value for key, value in event.to_dict().items()
        }
        extra["turnspan_event"] = event
        # Keep the reference visible even with a stock StreamHandler.
        if isinstance(event, Diagnostic):
            log(
                level,
                "%s failed (%s) operation=%s code=%s recovery=%s request_id=%s failure_id=%s parent_failure_id=%s turn_id=%s execution_id=%s revision=%s state=%s",
                event.stage,
                event.exception_type,
                event.operation,
                event.code,
                event.recovery,
                event.request_id,
                event.failure_id,
                event.parent_failure_id,
                event.turn_id,
                event.execution_id,
                event.revision,
                event.state,
                extra=extra,
            )
        else:
            log(
                level,
                "%s %s delivery=%s state=%s request_id=%s turn_id=%s execution_id=%s revision=%s http_status=%s failure_id=%s reused_tool_call_id_count=%s model_responses=%s input_tokens=%s output_tokens=%s",
                event.operation,
                event.outcome,
                event.delivery,
                event.state,
                event.request_id,
                event.turn_id,
                event.execution_id,
                event.revision,
                event.http_status,
                event.failure_id,
                event.reused_tool_call_id_count,
                event.model_responses,
                event.input_tokens,
                event.output_tokens,
                extra=extra,
            )
        if handler is not None:
            try:
                handler(event)
            except Exception, asyncio.CancelledError:
                log(
                    logging.WARNING,
                    "Turnspan diagnostic observer failed request_id=%s",
                    event.request_id,
                )


def log_failure(
    stage: Stage,
    error: BaseException,
    *,
    turn_id: str | None = None,
    level: int = logging.ERROR,
    state: TurnState | None = None,
    parent: BaseException | None = None,
) -> Diagnostic:
    """Report a failure once, returning the decision used for visitor recovery."""
    request = current_request()
    failure = request.failure(error) if request else Failure()
    if failure.report is not None:
        return failure.report
    stage = failure.stage or stage
    parent_id = None
    if request:
        turn_id = turn_id or request.turn_id
        if isinstance(parent, Exception) and parent is not error:
            parent_id = request.failure(parent).failure_id
        elif request.terminal is not None:
            parent_id = request.terminal.failure_id
    code = stage.code
    if (
        stage is Stage.EXECUTE
        and isinstance(error, TurnspanError)
        and isinstance(type(error).reason, FailureCode)
    ):
        code = type(error).reason
    severity: Literal["warning", "error"] = (
        "warning" if level == logging.WARNING else "error"
    )
    attempt = request.attempt if request and request.turn_id == turn_id else None
    diagnostic = Diagnostic(
        execution_id=attempt.execution_id if attempt else None,
        revision=attempt.revision if attempt else None,
        operation=request.operation if request else Operation.REQUEST,
        failure_id=failure.failure_id,
        parent_failure_id=parent_id,
        stage=stage,
        code=code,
        request_id=request.request_id if request else None,
        turn_id=turn_id,
        exception_type=type(error).__name__,
        severity=severity,
        recovery=recovery_for(stage, error, state),
        outcome=failure_outcome(stage, state),
        state=state,
        elapsed_ms=request.elapsed_ms() if request else None,
    )
    failure.report = diagnostic
    _publish(diagnostic, request.observer if request else None, level)
    return diagnostic


def finish_request(
    scope: RequestScope,
    delivery: Delivery,
    *,
    outcome: Outcome | None = None,
    http_status: int | None = None,
) -> None:
    """Close the outer boundary once, independently of any reporting failures."""
    if scope.ended:
        return
    scope.ended = True
    failure = scope.terminal
    state = scope.state
    if outcome is None:
        if state is TurnState.SUPERSEDED:
            outcome = Outcome.SUPERSEDED
        elif state in (TurnState.COMPLETED, TurnState.WAITING):
            # A disconnect can arrive after the conversation was saved.
            outcome = Outcome.SUCCEEDED
        elif failure and failure.outcome is Outcome.REJECTED:
            outcome = Outcome.REJECTED
        elif state is TurnState.FAILED:
            outcome = Outcome.FAILED
        elif state is TurnState.CANCELLED or delivery in (
            Delivery.CANCELLED,
            Delivery.DISCONNECTED,
        ):
            outcome = Outcome.CANCELLED
        elif state is TurnState.ABANDONED:
            outcome = Outcome.FAILED
        elif failure:
            outcome = failure.outcome
        elif scope.error_event:
            outcome = Outcome.REJECTED
        elif scope.turn_id and state is None:
            outcome = Outcome.UNCONFIRMED
        else:
            outcome = Outcome.SUCCEEDED
    event = RequestOutcome(
        execution_id=scope.attempt.execution_id if scope.attempt else None,
        revision=scope.attempt.revision if scope.attempt else None,
        request_id=scope.request_id,
        operation=scope.operation,
        turn_id=scope.turn_id,
        state=state,
        elapsed_ms=scope.elapsed_ms(),
        outcome=outcome,
        delivery=delivery,
        failure_id=failure.failure_id if failure else None,
        http_status=http_status,
        reused_tool_call_id_count=scope.reused_tool_call_id_count,
        model_responses=scope.model_responses,
        input_tokens=scope.input_tokens,
        output_tokens=scope.output_tokens,
    )
    _publish(event, scope.finished, logging.INFO)
