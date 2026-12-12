"""Scope opaque request references to admission, stream reads and cleanup."""

from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from time import monotonic
from typing import TYPE_CHECKING, Any, Concatenate
from uuid import uuid4

from .errors import BaseStreamError, StorageError

if TYPE_CHECKING:
    from .diagnostics import DiagnosticHandler
    from .server import Server


@dataclass(frozen=True, slots=True)
class RequestScope:
    observer: DiagnosticHandler | None = field(default=None, repr=False)
    request_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    started_at: float = field(default_factory=monotonic, init=False)

    # Shared by producer and consumer tasks only for this request. Do not
    # retain exceptions, their tracebacks, or their private inputs.
    _stages: dict[int, str] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def remember_stage(self, error: Exception, stage: str) -> None:
        self._stages.setdefault(id(error), stage)

    def stage_for(self, error: BaseException) -> str | None:
        return self._stages.get(id(error))

    @contextmanager
    def activate(self) -> Iterator[None]:
        # Each read can run in a different task. Never hold a ContextVar token
        # across a yield back to the application.
        with _active.set(self):
            yield


_active: ContextVar[RequestScope | None] = ContextVar("turnspan_request", default=None)


def current_request() -> RequestScope | None:
    return _active.get()


@contextmanager
def request_scope(
    *, observer: DiagnosticHandler | None = None, fresh: bool = False
) -> Iterator[RequestScope]:
    scope = current_request()
    if scope is not None and not fresh and scope.observer is observer:
        yield scope
        return
    scope = RequestScope(observer)
    with scope.activate():
        yield scope


def scoped[S: Server, R, **P](
    method: Callable[Concatenate[S, P], Coroutine[Any, Any, R]],
) -> Callable[Concatenate[S, P], Coroutine[Any, Any, R]]:
    """Share one request across nested operations such as approving and resuming."""

    @wraps(method)
    async def invoke(server: S, /, *args: P.args, **kwargs: P.kwargs) -> R:
        with request_scope(observer=server._on_diagnostic):
            return await method(server, *args, **kwargs)

    return invoke


@contextmanager
def failure_stage(operation: str) -> Iterator[None]:
    """Preserve the innermost stage across task boundaries without wrapping errors."""
    try:
        yield
    except Exception as error:
        request = current_request()
        if request is not None:
            request.remember_stage(error, operation)
        raise


@contextmanager
def storage_stage(operation: str) -> Iterator[None]:
    """Keep SDK-managed store calls private even inside a public callback."""
    with failure_stage(operation):
        try:
            yield
        except BaseStreamError:
            raise StorageError("The store could not confirm the operation.") from None
