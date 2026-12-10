"""Diagnostics emitted by the Turnspan SDK."""

import logging

logger = logging.getLogger("turnspan")


def log_failure(
    operation: str,
    error: BaseException,
    *,
    turn_id: str | None = None,
    level: int = logging.ERROR,
) -> None:
    """Report an SDK operation and exception class without formatting private data."""
    error_type = type(error).__name__
    logger.log(
        level,
        "%s failed (%s)",
        operation,
        error_type,
        extra={
            "turnspan_operation": operation,
            "turnspan_error_type": error_type,
            "turnspan_turn_id": turn_id,
        },
    )
