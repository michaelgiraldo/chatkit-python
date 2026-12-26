"""Run a turn and record its durable outcome."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING

from ._recovery import recovery_event
from ._request import current_request, failure_stage
from ._stream import _closing_stream
from ._turn_events import deliver_turn_events
from .diagnostics import Stage
from .errors import (
    ApprovalError,
    ConflictError,
    NotFoundError,
    ThreadInactiveError,
    TurnSupersededError,
)
from .events import (
    ErrorEvent,
    ThreadItemRemovedEvent,
    ThreadItemReplacedEvent,
    ThreadStreamEvent,
)
from .logger import log_failure
from .store import ThreadStore
from .turns import (
    ApprovalTurn,
    ClientToolTurn,
    StructuredInputTurn,
    Turn,
    TurnOutcome,
    TurnState,
    _RejectedAgentOutput,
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
    except Exception as error:
        log_failure(Stage.FINISH_TURN, error, turn_id=turn_id)
        raise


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
    # A stream can sit unopened while the app changes its tools. The store
    # consumes the accepted checkpoint on start, so check before that write.
    if isinstance(turn.input, ApprovalTurn):
        try:
            server._verify_approval_checkpoint(
                turn.input.checkpoint, turn_id, turn.input.decisions
            )
        except ApprovalError:
            await read_state()
            raise

    # Only the stream that wins start may finish this turn.
    try:
        await server.store.start_turn(thread.id, turn_id, context)
    except TurnSupersededError, NotFoundError:
        await read_state()
        return
    except ThreadInactiveError:
        # The thread closed between admission and the first stream read.
        # A receipt can be reopened. A plain stream has no other owner.
        if isinstance(turn.input, (ApprovalTurn, ClientToolTurn, StructuredInputTurn)):
            await read_state()
        else:
            await settle(TurnOutcome.CANCELLED)
        yield ErrorEvent(
            message="This thread is locked or closed. Reload the conversation."
        )
        return
    except ConflictError as error:
        if isinstance(turn.input, (ApprovalTurn, ClientToolTurn, StructuredInputTurn)):
            # Only a claimed or settled receipt explains a duplicate start.
            # An accepted receipt still needs execution; surface its start error.
            if await read_state() is not TurnState.ACCEPTED:
                return
        log_failure(Stage.START_TURN, error, turn_id=turn_id)
        raise
    except Exception as error:
        log_failure(Stage.START_TURN, error, turn_id=turn_id)
        raise

    propagating_error = False
    try:
        for event in initial_events or ():
            with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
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
            try:
                async for event in events:
                    if isinstance(event, ErrorEvent):
                        outcome = TurnOutcome.FAILED
                    yield event
            except _RejectedAgentOutput as rejection:
                outcome = TurnOutcome.FAILED
                report = log_failure(
                    Stage.AGENT_GUARDRAIL, rejection.reason, turn_id=turn_id
                )
                if rejection.item_ids:
                    try:
                        await server.store.delete_thread_items(
                            thread.id, rejection.item_ids, context, turn_id=turn_id
                        )
                    except NotFoundError, TurnSupersededError:
                        raise
                    except Exception as error:
                        log_failure(
                            Stage.RETRACT_AGENT_OUTPUT,
                            error,
                            turn_id=turn_id,
                            parent=rejection.reason,
                        )
                    else:
                        for item_id in rejection.item_ids:
                            with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
                                await server.store.require_current_turn(
                                    thread.id, turn_id, context
                                )
                            yield ThreadItemRemovedEvent(item_id=item_id)
                with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
                    await server.store.require_current_turn(thread.id, turn_id, context)
                yield recovery_event(report)
    except TurnSupersededError, NotFoundError:
        outcome = TurnOutcome.SUPERSEDED
    except asyncio.CancelledError, GeneratorExit:
        propagating_error = True
        # A client may close as soon as it receives the error event.
        if outcome is not TurnOutcome.FAILED:
            outcome = TurnOutcome.CANCELLED
        raise
    except Exception as error:
        propagating_error = True
        outcome = TurnOutcome.FAILED
        report = log_failure(Stage.RUN_TURN, error, turn_id=turn_id)
        if request := current_request():
            request.mark_terminal(report)
        raise
    finally:
        try:
            state = await settle(outcome)
        except Exception:
            # The store reported its finish error. A second failure must not
            # replace the exception or cancellation already returning to the caller.
            if not propagating_error:
                raise
        else:
            if state is None or state is TurnState.SUPERSEDED:
                outcome = TurnOutcome.SUPERSEDED
            elif state in (
                TurnState.COMPLETED,
                TurnState.WAITING,
                TurnState.FAILED,
                TurnState.CANCELLED,
            ):
                outcome = TurnOutcome(state.value)
            if server._on_turn_finished is not None:
                try:
                    await server._on_turn_finished(turn, outcome)
                except asyncio.CancelledError as error:
                    # A cancelled observer is distinct from cancellation of the request.
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise
                    log_failure(
                        Stage.ON_TURN_FINISHED, error, turn_id=turn_id, state=state
                    )
                except Exception as error:
                    log_failure(
                        Stage.ON_TURN_FINISHED, error, turn_id=turn_id, state=state
                    )
