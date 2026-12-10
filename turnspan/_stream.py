"""Shared ownership helpers for asynchronous streams."""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

from .logger import log_failure


async def _close_stream(stream: AsyncIterator[object]) -> None:
    # App action handlers may yield iterators without aclose().
    close = getattr(stream, "aclose", None)
    if close is not None:
        await close()


async def _close_after_error(
    stream: AsyncIterator[object], *, turn_id: str | None = None
) -> None:
    try:
        await _close_stream(stream)
    except Exception as error:
        log_failure("close_interrupted_stream", error, turn_id=turn_id)


@asynccontextmanager
async def _closing_stream[TEvent](
    stream: AsyncIterator[TEvent],
) -> AsyncGenerator[AsyncIterator[TEvent]]:
    try:
        yield stream
    except BaseException:
        await _close_after_error(stream)
        raise
    else:
        await _close_stream(stream)
