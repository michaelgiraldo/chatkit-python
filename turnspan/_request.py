"""Request-local correlation shared by admission, stream reads and cleanup."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from .diagnostics import Diagnostic, DiagnosticHandler, Operation, OutcomeHandler, Stage
from .errors import BaseStreamError, StorageError
from .execution import ExecutionAttempt
from .turns import TurnState


@dataclass(slots=True)
class Failure:
    failure_id: str = field(default_factory=lambda: uuid4().hex)
    stage: Stage | None = None
    report: Diagnostic | None = None


class _FailureToken:
    __slots__ = ()


def _identity(error: BaseException) -> _FailureToken:
    # An opaque token travels with a re-raised exception across tasks. Its holder
    # has no reference back to the exception, its traceback, or the request.
    attributes = BaseException.__dict__["__dict__"].__get__(error)
    token = attributes.setdefault("_turnspan_identity", _FailureToken())
    if type(token) is not _FailureToken:
        token = attributes["_turnspan_identity"] = _FailureToken()
    return token


def share_identity(source: BaseException, replacement: BaseException) -> None:
    vars(replacement)["_turnspan_identity"] = _identity(source)


@dataclass(slots=True, eq=False)
class RequestScope:
    observer: DiagnosticHandler | None = field(default=None, repr=False)
    finished: OutcomeHandler | None = field(default=None, repr=False)
    owner: object | None = field(default=None, repr=False)
    operation: Operation = Operation.REQUEST
    request_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    started_at: float = field(default_factory=monotonic, init=False)
    turn_id: str | None = None
    attempt: ExecutionAttempt | None = None
    state: TurnState | None = None
    terminal: Diagnostic | None = None
    error_event: bool = False
    reused_tool_call_id_count: int = field(default=0, init=False)
    model_responses: int = field(default=0, init=False)
    input_tokens: int = field(default=0, init=False)
    output_tokens: int = field(default=0, init=False)
    ended: bool = False
    _failures: dict[object, Failure] = field(
        default_factory=dict, init=False, repr=False
    )

    def failure(self, error: BaseException) -> Failure:
        key = _identity(error)
        if key not in self._failures:
            self._failures[key] = Failure()
        return self._failures[key]

    def mark_terminal(self, report: Diagnostic) -> None:
        # Cleanup can fail before the original exception reaches the caller.
        if (
            self.terminal is None
            or self.terminal.parent_failure_id == report.failure_id
        ):
            self.terminal = report

    def elapsed_ms(self) -> int:
        return int((monotonic() - self.started_at) * 1000)

    @contextmanager
    def activate(self) -> Iterator[None]:
        # Never hold a ContextVar token across a yield back to the application.
        with _active.set(self):
            yield


_active: ContextVar[RequestScope | None] = ContextVar("turnspan_request", default=None)


def current_request() -> RequestScope | None:
    return _active.get()


def bind_turn(turn_id: str, state: TurnState | None = None) -> None:
    request = current_request()
    if request is not None:
        if request.turn_id != turn_id:
            request.attempt = None
        request.turn_id, request.state = turn_id, state


@contextmanager
def request_scope(
    *,
    observer: DiagnosticHandler | None = None,
    finished: OutcomeHandler | None = None,
    owner: object | None = None,
    fresh: bool = False,
) -> Iterator[RequestScope]:
    scope = current_request()
    if (
        scope is not None
        and not fresh
        and not scope.ended
        and scope.owner is owner
        and scope.observer is observer
    ):
        yield scope
        return
    scope = RequestScope(observer, finished, owner)
    with scope.activate():
        yield scope


@contextmanager
def failure_stage(operation: Stage) -> Iterator[None]:
    """Preserve the innermost stage without changing the exception the app catches."""
    try:
        yield
    except (Exception, asyncio.CancelledError) as error:
        request = current_request()
        if request is not None:
            failure = request.failure(error)
            failure.stage = failure.stage or operation
        raise


@contextmanager
def storage_stage(operation: Stage) -> Iterator[None]:
    """Keep SDK-managed store calls private even inside a public callback."""
    with failure_stage(operation):
        try:
            yield
        except BaseStreamError:
            raise StorageError("The store could not confirm the operation.") from None
