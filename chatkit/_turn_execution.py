"""Run a turn and record its durable outcome."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING

from ._stream import _closing_stream
from ._turn_events import deliver_turn_events
from .events import (
    ErrorEvent,
    ThreadItemDoneEvent,
    ThreadItemRemovedEvent,
    ThreadItemReplacedEvent,
    ThreadStreamEvent,
)
from .logger import logger
from .models import ClientToolCallItem, StructuredInputItem
from .store import NotFoundError, ThreadStore, TurnSupersededError
from .turns import ApprovalRequired, Turn, TurnOutcome, TurnState

if TYPE_CHECKING:
    from .server import ChatKitServer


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
    server: ChatKitServer[TContext],
    turn: Turn[TContext],
    *,
    settle: Callable[[TurnOutcome], Awaitable[TurnState | None]],
    initial_events: list[ThreadStreamEvent] | None,
    form_update: ThreadItemReplacedEvent | None,
) -> AsyncIterator[ThreadStreamEvent]:
    outcome = TurnOutcome.COMPLETED
    pending_inputs: set[str] = set()
    started = False
    thread, turn_id, context = turn.thread, turn.id, turn.context
    try:
        await server.store.start_turn(thread.id, turn_id, context)
        started = True
        for event in initial_events or ():
            await server.store.require_current_turn(thread.id, turn_id, context)
            yield event
        async with _closing_stream(
            deliver_turn_events(
                server,
                thread,
                turn_id,
                context,
                lambda: server.respond(turn),
                form_update=form_update,
            )
        ) as events:
            async for event in events:
                match event:
                    case ApprovalRequired():
                        if outcome is TurnOutcome.COMPLETED:
                            outcome = TurnOutcome.WAITING
                        continue
                    case ErrorEvent():
                        outcome = TurnOutcome.FAILED
                    case (
                        ThreadItemDoneEvent(item=item)
                        | ThreadItemReplacedEvent(item=item)
                    ):
                        if (
                            isinstance(item, (ClientToolCallItem, StructuredInputItem))
                            and item.status == "pending"
                        ):
                            pending_inputs.add(item.id)
                        else:
                            pending_inputs.discard(item.id)
                    case ThreadItemRemovedEvent(item_id=item_id):
                        pending_inputs.discard(item_id)
                yield event
        if outcome is TurnOutcome.COMPLETED and pending_inputs:
            outcome = TurnOutcome.WAITING
    except TurnSupersededError, NotFoundError:
        outcome = TurnOutcome.SUPERSEDED
    except asyncio.CancelledError, GeneratorExit:
        outcome = TurnOutcome.CANCELLED
        raise
    except Exception:
        outcome = TurnOutcome.FAILED
        raise
    finally:
        state = await settle(outcome)
        if started:
            if state is None or state is TurnState.SUPERSEDED:
                outcome = TurnOutcome.SUPERSEDED
            elif state is TurnState.WAITING:
                outcome = TurnOutcome.WAITING
            try:
                await server.on_turn_finished(turn, outcome)
            except Exception:
                logger.exception("Error in on_turn_finished")
