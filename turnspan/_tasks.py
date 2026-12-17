"""Wait for SDK-owned work without transferring cancellation to the worker."""

import asyncio


async def wait_for_task[T](task: asyncio.Task[T]) -> T:
    # The owner observes the result. Some asyncio.shield versions also send
    # a worker's exception to the loop logger after the waiter is cancelled.
    if not task.done():
        await asyncio.wait((task,))
    return task.result()


async def settle_task[T](task: asyncio.Future[T]) -> T:
    """Finish observing a worker after its caller has already been cancelled."""
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError:
            continue
    return task.result()
