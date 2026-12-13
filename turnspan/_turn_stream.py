"""Pull events from one turn execution and stop superseded local work."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from logging import WARNING

from ._stream import _closing_stream
from .diagnostics import Stage
from .errors import NotFoundError, TurnSupersededError
from .logger import log_failure


async def pull_turn_events[T](
    source: Callable[[], AsyncIterator[T]],
    changed: asyncio.Event,
    require_current: Callable[[], Awaitable[None]],
    *,
    turn_id: str,
) -> AsyncIterator[T]:
    """Read from one execution task on demand and react to local turn replacement."""
    demand = asyncio.Event()
    ready = asyncio.Event()
    response: asyncio.Queue[T] = asyncio.Queue(maxsize=1)
    superseded = False

    async def produce() -> None:
        try:
            async with _closing_stream(aiter(source())) as events:
                while True:
                    await demand.wait()
                    demand.clear()
                    event = await anext(events, None)
                    if event is None:
                        return
                    response.put_nowait(event)
                    ready.set()
        finally:
            ready.set()

    async def watch() -> None:
        nonlocal superseded
        while True:
            await changed.wait()
            changed.clear()
            try:
                await require_current()
            except TurnSupersededError, NotFoundError:
                superseded = True
                producer.cancel()
                ready.set()
                return
            except Exception as exc:
                log_failure(
                    Stage.CHECK_TURN_OWNERSHIP, exc, turn_id=turn_id, level=WARNING
                )

    producer = asyncio.create_task(produce(), name="turnspan-turn")
    watcher = asyncio.create_task(watch(), name="turnspan-turn-owner")
    try:
        while True:
            demand.set()
            await ready.wait()
            if superseded:
                raise TurnSupersededError("The turn no longer owns this thread.")
            if response.empty():
                await producer
                return
            ready.clear()
            yield response.get_nowait()
    finally:
        watcher.cancel()
        if not superseded and not producer.done():
            producer.cancel()
        with suppress(asyncio.CancelledError):
            await watcher
        # Observe the producer result when the consumer did not read to the end.
        with suppress(asyncio.CancelledError, Exception):
            await producer
