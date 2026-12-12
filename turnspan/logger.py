"""Diagnostics emitted by the Turnspan SDK."""

import asyncio
import logging
from typing import TYPE_CHECKING

from ._request import current_request

if TYPE_CHECKING:
    from .turns import TurnState

logger = logging.getLogger("turnspan")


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
    """Report an SDK operation and exception class without formatting private data."""
    request = current_request()
    error_type = type(error).__name__
    log(
        level,
        "%s failed (%s)",
        operation,
        error_type,
        extra={
            "turnspan_operation": operation,
            "turnspan_request_id": request.request_id if request else None,
            "turnspan_error_type": error_type,
            "turnspan_turn_id": turn_id,
            "turnspan_state": state,
        },
    )
