"""Request references and the safe diagnostic contract for host applications."""

from collections.abc import Callable
from dataclasses import dataclass

from ._request import current_request
from .errors import FailureCode, Recovery
from .turns import TurnState


def current_request_id() -> str | None:
    """Get the server-generated reference inside a request, stream or callback."""
    request = current_request()
    return request.request_id if request else None


@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostic:
    """Safe failure metadata. State is present only when confirmed by the store."""

    request_id: str | None
    turn_id: str | None
    operation: str
    code: FailureCode
    exception_type: str
    recovery: Recovery
    state: TurnState | None
    elapsed_ms: int | None


type DiagnosticHandler = Callable[[Diagnostic], None]
