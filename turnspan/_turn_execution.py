"""Run a turn and record its durable outcome."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING

from ._stream import _closing_stream
from ._turn_events import deliver_turn_events
from .events import ErrorEvent, ThreadItemReplacedEvent, ThreadStreamEvent
from .logger import logger
from .store import ConflictError, NotFoundError, ThreadStore, TurnSupersededError
from .turns import (
    ApprovalTurn,
    ClientToolTurn,
    StructuredInputTurn,
    Turn,
    TurnOutcome,
    TurnState,
)

if TYPE_CHECKING:
    from .server import Server


async def finish_turn[TContext](
    store: ThreadStore[TContext],
    thread_id: str,
    turn_id: str,
    outcome: TurnOutcome,
    context: TContext,
) -> TurnState | None:
    try:
        return await store.finish_turn(thread_id, turn_id, outcome, context)
    except NotFoundError:
        # Deleting a thread also removes its turn records.
        return None


async def run_turn[TContext](
    server: Server[TContext],
    turn: Turn[TContext],
    *,
    settle: Callable[[TurnOutcome], Awaitable[TurnState | None]],
    read_state: Callable[[], Awaitable[TurnState | None]],
    initial_events: list[ThreadStreamEvent] | None,
    form_update: ThreadItemReplacedEvent | None,
) -> AsyncIterator[ThreadStreamEvent]:
    outcome = TurnOutcome.COMPLETED
    thread, turn_id, context = turn.thread, turn.id, turn.context
    # Only the stream that wins start may finish this turn.
    try:
        await server.store.start_turn(thread.id, turn_id, context)
    except TurnSupersededError, NotFoundError:
        await read_state()
        return
    except ConflictError:
        if isinstance(turn.input, (ApprovalTurn, ClientToolTurn, StructuredInputTurn)):
            # Only a claimed or settled receipt explains a duplicate start.
            # An accepted receipt still needs execution; surface its start error.
            if await read_state() is not TurnState.ACCEPTED:
                return
        raise
    try:
        for event in initial_events or ():
            await server.store.require_current_turn(thread.id, turn_id, context)
            yield event
        async with _closing_stream(
            deliver_turn_events(
                server,
                thread,
                turn_id,
                context,
                lambda: server._response_events(turn),
                form_update=form_update,
            )
        ) as events:
            async for event in events:
                if isinstance(event, ErrorEvent):
                    outcome = TurnOutcome.FAILED
                yield event
    except TurnSupersededError, NotFoundError:
        outcome = TurnOutcome.SUPERSEDED
    except asyncio.CancelledError, GeneratorExit:
        # A client may close as soon as it receives the error event.
        if outcome is not TurnOutcome.FAILED:
            outcome = TurnOutcome.CANCELLED
        raise
    except Exception:
        outcome = TurnOutcome.FAILED
        raise
    finally:
        state = await settle(outcome)
        if state is None or state is TurnState.SUPERSEDED:
            outcome = TurnOutcome.SUPERSEDED
        elif state in (TurnState.COMPLETED, TurnState.WAITING):
            outcome = TurnOutcome(state.value)
        try:
            if server._on_turn_finished is not None:
                await server._on_turn_finished(turn, outcome)
        except Exception:
            logger.exception("Error in on_turn_finished")
