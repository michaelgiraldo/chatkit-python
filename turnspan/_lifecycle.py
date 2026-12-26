"""Own the outer request once and reconcile ambiguous turn writes."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from copy import copy
from functools import wraps
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Concatenate

from pydantic import JsonValue, TypeAdapter

from ._recovery import ReportedFailure
from ._request import bind_turn, current_request, request_scope
from .diagnostics import Delivery, Diagnostic, Operation, Outcome, Stage, _command_name
from .errors import (
    BaseStreamError,
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    RequestError,
)
from .execution import OperationBinding
from .logger import finish_request, log_failure
from .models import UserMessageTagContent
from .operations import AddUserMessage, CreateThread, StreamWidgetAction
from .store import ThreadStore

if TYPE_CHECKING:
    from .server import Server


_JSON_PAYLOAD = TypeAdapter(JsonValue)


def bind_operation(
    operation: CreateThread | AddUserMessage | StreamWidgetAction, key: str
) -> OperationBinding:
    """Fingerprint typed inputs before assigning IDs or running application hooks."""
    if not isinstance(key, str) or not key.strip() or len(key) > 256:
        raise InvalidOperationError(
            "Use a nonblank operation key of up to 256 characters."
        )
    try:
        # Restrict Any fields to JSON. Coercing keys or special values to
        # strings could conflate distinct action arguments with one another.
        # Check before model_dump can discard fields from nested models.
        if isinstance(operation, StreamWidgetAction):
            _JSON_PAYLOAD.validate_python(operation.action.payload, strict=True)
        else:
            for part in operation.input.content:
                if isinstance(part, UserMessageTagContent):
                    _JSON_PAYLOAD.validate_python(part.data, strict=True)
        payload = _JSON_PAYLOAD.validate_python(
            operation.model_dump(warnings="error"), strict=True
        )
        encoded = json.dumps(
            [_command_name(operation), payload],
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return OperationBinding(
            key_digest=sha256(key.encode()).hexdigest(),
            payload_digest=sha256(encoded.encode()).hexdigest(),
        )
    except TypeError, ValueError, RecursionError:
        raise InvalidOperationError(
            "Keyed operations require a valid key and JSON payload."
        ) from None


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
