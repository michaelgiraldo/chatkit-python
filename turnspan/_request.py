"""Scope opaque request references to admission, stream reads and cleanup."""

from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from time import monotonic
from typing import TYPE_CHECKING, Any, Concatenate
from uuid import uuid4

if TYPE_CHECKING:
    from .diagnostics import DiagnosticHandler
    from .server import Server


@dataclass(frozen=True, slots=True)
class RequestScope:
    observer: DiagnosticHandler | None = field(default=None, repr=False)
    request_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    started_at: float = field(default_factory=monotonic, init=False)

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
    if scope is not None and not fresh:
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
