"""Own the outer request once and reconcile ambiguous turn writes."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from copy import copy
from functools import wraps
from typing import TYPE_CHECKING, Any, Concatenate

from ._recovery import ReportedFailure
from ._request import bind_turn, current_request, request_scope
from .diagnostics import Delivery, Diagnostic, Operation, Outcome, Stage
from .errors import (
    BaseStreamError,
    ConflictError,
    NotFoundError,
    RequestError,
)
from .logger import finish_request, log_failure
from .store import ThreadStore

if TYPE_CHECKING:
    from .server import Server


async def reconcile[TContext](
    store: ThreadStore[TContext],
    thread_id: str,
    turn_id: str,
    context: TContext,
    stage: Stage,
    error: Exception,
) -> Diagnostic:
    """Read only the attempted write, in its original authorization scope."""
    try:
        state = await store.load_turn_state(thread_id, turn_id, context)
    except NotFoundError:
        state = None
    except Exception as read_error:
        primary = log_failure(stage, error, turn_id=turn_id)
        log_failure(Stage.RECONCILE_TURN, read_error, parent=error, turn_id=turn_id)
        return primary
    return log_failure(stage, error, turn_id=turn_id, state=state)


@asynccontextmanager
async def admission[TContext](
    store: ThreadStore[TContext],
    thread_id: str,
    turn_id: str,
    context: TContext,
    stage: Stage,
) -> AsyncIterator[None]:
    """A proposed ID is evidence of an attempt, never evidence of acceptance."""
    bind_turn(turn_id)
    try:
        yield
    except ConflictError, NotFoundError, RequestError:
        raise
    except Exception as error:
        report = await reconcile(store, thread_id, turn_id, context, stage, error)
        bind_turn(turn_id, report.state)
        if isinstance(error, BaseStreamError):
            raise ReportedFailure(error) from None
        raise


def scoped(operation: Operation):
    def decorate[S: Server, R, **P](
        method: Callable[Concatenate[S, P], Coroutine[Any, Any, R]],
    ) -> Callable[Concatenate[S, P], Coroutine[Any, Any, R]]:
        @wraps(method)
        async def invoke(server: S, /, *args: P.args, **kwargs: P.kwargs) -> R:
            from .server import StreamingResult

            caller = current_request()
            with request_scope(
                observer=server._on_diagnostic,
                finished=server._on_request_finished,
                owner=server._request_owner,
            ) as scope:
                if scope is caller:
                    if (
                        operation is Operation.REQUEST
                        and scope.operation is not Operation.REQUEST
                    ):
                        # An app can start a separate conversation from inside a hook.
                        # Share correlation and deduplication, isolate its turn and outcome.
                        with copy(scope).activate():
                            return await method(server, *args, **kwargs)
                    return await method(server, *args, **kwargs)
                scope.operation = operation
                try:
                    result = await method(server, *args, **kwargs)
                except ConflictError, NotFoundError, RequestError:
                    finish_request(scope, Delivery.FAILED, outcome=Outcome.REJECTED)
                    raise
                except asyncio.CancelledError:
                    finish_request(scope, Delivery.CANCELLED)
                    raise
                except Exception as error:
                    scope.mark_terminal(log_failure(Stage.EXECUTE, error))
                    finish_request(scope, Delivery.FAILED)
                    raise
                if isinstance(result, StreamingResult):
                    result._owns_request = True
                else:
                    finish_request(scope, Delivery.RETURNED)
                return result

        return invoke

    return decorate
