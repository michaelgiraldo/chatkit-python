"""Persist, filter, and deliver events from one turn."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING

from ._browser_output import browser_event
from ._client_tools import _ClientToolHandoffs
from ._lifecycle import reconcile
from ._pending_items import track_pending_item
from ._recovery import PublicStreamFailure, recovery_event
from ._request import failure_stage
from ._stream import _closing_stream
from .diagnostics import Stage
from .errors import (
    NotFoundError,
    TurnSupersededError,
)
from .events import (
    ErrorEvent,
    StreamOptions,
    StreamOptionsEvent,
    ThreadCreatedEvent,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemRemovedEvent,
    ThreadItemReplacedEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
    ThreadUpdatedEvent,
)
from .logger import log_failure
from .models import ClientToolCallItem, ThreadItem, ThreadMetadata
from .store import _require_approval_store
from .turns import (
    ApprovalRequired,
    ClientToolRequest,
    PersistWorkflow,
    TurnState,
    _CompletedModelReply,
    _ExecutionEvent,
    _RejectedAgentOutput,
    _SavedWidget,
)

if TYPE_CHECKING:
    from .server import Server

_TRANSIENT_OWNERSHIP_CHECK_INTERVAL = 0.25


async def deliver_turn_events[TContext](
    server: Server[TContext],
    thread: ThreadMetadata,
    turn_id: str,
    context: TContext,
    stream: Callable[[], AsyncIterator[_ExecutionEvent]],
    *,
    form_update: ThreadItemReplacedEvent | None = None,
) -> AsyncIterator[ThreadStreamEvent]:
    # Send initial stream options
    with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
        await server.store.require_current_turn(thread.id, turn_id, context)
    yield StreamOptionsEvent(
        stream_options=StreamOptions(allow_cancel=server._allow_cancel)
    )

    # Keep track of items that were streamed but not yet saved
    # so that we can persist them when the stream is cancelled.
    pending_items: dict[str, ThreadItem] = {}
    hidden_item_ids: set[str] = set()
    handoffs = _ClientToolHandoffs(server.store, thread.id, turn_id, context)
    stream_failed = False
    approval: ApprovalRequired | None = None
    loop = asyncio.get_running_loop()

    operation = Stage.CHECK_TURN_OWNERSHIP
    try:
        if form_update is not None:
            with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
                await server.store.require_current_turn(thread.id, turn_id, context)
            yield form_update
        with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
            await server.store.require_current_turn(thread.id, turn_id, context)
        next_check = loop.time() + _TRANSIENT_OWNERSHIP_CHECK_INTERVAL
        operation = Stage.READ_TURN_EVENT
        async with _closing_stream(aiter(stream())) as events:
            while True:
                operation = Stage.READ_TURN_EVENT
                event = await anext(events, None)
                if event is None:
                    break
                operation = Stage.APPLY_TURN_EVENT
                match event:
                    case (
                        ThreadItemAddedEvent(item=ClientToolCallItem())
                        | ThreadItemDoneEvent(item=ClientToolCallItem())
                        | ThreadItemReplacedEvent(item=ClientToolCallItem())
                    ):
                        raise ValueError("Publish client tools with ClientToolRequest")
                    case ApprovalRequired() as request:
                        if stream_failed:
                            continue
                        approval = request
                        break
                    case ClientToolRequest() as request:
                        if stream_failed:
                            continue
                        operation = Stage.REGISTER_CLIENT_TOOL_CALL
                        await handoffs.register(request)
                        event = ThreadItemDoneEvent(item=request.item)
                    case _SavedWidget(item=item):
                        event = ThreadItemReplacedEvent(item=item)
                        pending_items.pop(item.id, None)
                    case _CompletedModelReply(
                        item=item, exchange=exchange, finish_turn=finish
                    ):
                        if stream_failed:
                            continue
                        operation = Stage.COMMIT_MODEL_REPLY
                        await server.store.commit_model_reply(
                            thread.id,
                            turn_id,
                            item,
                            exchange,
                            context,
                            finish_turn=finish,
                        )
                        pending_items.pop(item.id, None)
                        event = ThreadItemDoneEvent(item=item)
                    case ThreadItemDoneEvent():
                        operation = Stage.ADD_THREAD_ITEM
                        await server.store.add_thread_item(
                            thread.id, event.item, context=context, turn_id=turn_id
                        )
                        pending_items.pop(event.item.id, None)
                    case ThreadItemRemovedEvent():
                        operation = Stage.DELETE_THREAD_ITEM
                        await server.store.delete_thread_item(
                            thread.id,
                            event.item_id,
                            context=context,
                            turn_id=turn_id,
                        )
                        pending_items.pop(event.item_id, None)
                        handoffs.forget(event.item_id)
                    case ThreadItemReplacedEvent():
                        operation = Stage.SAVE_ITEM
                        await server.store.save_item(
                            thread.id, event.item, context=context, turn_id=turn_id
                        )
                        pending_items.pop(event.item.id, None)
                    case PersistWorkflow(item=item, replace=True):
                        operation = Stage.SAVE_ITEM
                        await server.store.save_item(
                            thread.id, item, context=context, turn_id=turn_id
                        )
                        continue
                    case PersistWorkflow(item=item):
                        operation = Stage.ADD_THREAD_ITEM
                        await server.store.add_thread_item(
                            thread.id, item, context=context, turn_id=turn_id
                        )
                        continue
                    case ThreadItemAddedEvent() | ThreadItemUpdatedEvent():
                        track_pending_item(pending_items, event)
                    case ErrorEvent():
                        stream_failed = True
                        await handoffs.cancel()

                if (
                    isinstance(
                        event,
                        (
                            ErrorEvent,
                            ThreadCreatedEvent,
                            ThreadUpdatedEvent,
                            ThreadItemDoneEvent,
                            ThreadItemRemovedEvent,
                            ThreadItemReplacedEvent,
                        ),
                    )
                    or loop.time() >= next_check
                ):
                    operation = Stage.CHECK_TURN_OWNERSHIP
                    await server.store.require_current_turn(thread.id, turn_id, context)
                    next_check = loop.time() + _TRANSIENT_OWNERSHIP_CHECK_INTERVAL
                operation = Stage.BROWSER_EVENT
                visible = browser_event(event, hidden_item_ids)
                if visible is not None:
                    yield visible

        # Close the event producer before committing WAITING, so no producer work
        # from this turn remains after a reviewer can claim its checkpoint.
        if approval is not None:
            operation = Stage.PAUSE_FOR_APPROVAL
            try:
                store = _require_approval_store(server.store)
                await store.pause_for_approval(
                    thread.id, turn_id, approval.checkpoint, context
                )
            except TurnSupersededError:
                raise
            except NotFoundError:
                raise TurnSupersededError("The approval turn is unavailable") from None

    except asyncio.CancelledError, GeneratorExit:
        try:
            with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
                await server.store.require_current_turn(thread.id, turn_id, context)
            # A checkpoint or completed model reply may have committed during cancellation.
            if not stream_failed and (
                await server.store.load_turn_state(thread.id, turn_id, context)
                is TurnState.RUNNING
            ):
                await handoffs.cancel()
                await server._save_cancelled_turn(
                    thread, list(pending_items.values()), context, turn_id=turn_id
                )
        except NotFoundError, TurnSupersededError:
            pass
        except Exception as error:
            log_failure(Stage.SAVE_CANCELLED_TURN, error, turn_id=turn_id)
        raise
    except _RejectedAgentOutput:
        await handoffs.cancel()
        raise
    except TurnSupersededError:
        raise
    except Exception as error:
        # The producer also reads private store state. Only explicit application
        # boundaries can turn an exception into a visitor-facing event.
        if isinstance(error, PublicStreamFailure):
            failure = error.event
        else:
            if operation in (Stage.COMMIT_MODEL_REPLY, Stage.PAUSE_FOR_APPROVAL):
                report = await reconcile(
                    server.store, thread.id, turn_id, context, operation, error
                )
            else:
                report = log_failure(operation, error, turn_id=turn_id)
            failure = recovery_event(report)
        await handoffs.cancel()
        with failure_stage(Stage.CHECK_TURN_OWNERSHIP):
            await server.store.require_current_turn(thread.id, turn_id, context)
        yield failure
