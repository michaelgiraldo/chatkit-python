"""Persist, filter, and deliver events from one turn."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING

from ._browser_output import browser_event
from ._client_tools import _ClientToolHandoffs
from ._pending_items import track_pending_item
from ._recovery import recovery_event, recovery_for
from ._stream import _closing_stream
from .errors import (
    CustomStreamError,
    NotFoundError,
    StreamError,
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


def stream_error_event(error: CustomStreamError | StreamError) -> ErrorEvent:
    if isinstance(error, CustomStreamError):
        return ErrorEvent(message=error.message, allow_retry=error.allow_retry)
    return ErrorEvent(code=error.code, allow_retry=error.allow_retry)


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

    operation = "check_turn_ownership"
    try:
        if form_update is not None:
            await server.store.require_current_turn(thread.id, turn_id, context)
            yield form_update
        await server.store.require_current_turn(thread.id, turn_id, context)
        next_check = loop.time() + _TRANSIENT_OWNERSHIP_CHECK_INTERVAL
        operation = "read_turn_event"
        async with _closing_stream(aiter(stream())) as events:
            while True:
                operation = "read_turn_event"
                event = await anext(events, None)
                if event is None:
                    break
                operation = "apply_turn_event"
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
                        operation = "register_client_tool_call"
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
                        operation = "commit_model_reply"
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
                        operation = "add_thread_item"
                        await server.store.add_thread_item(
                            thread.id, event.item, context=context, turn_id=turn_id
                        )
                        pending_items.pop(event.item.id, None)
                    case ThreadItemRemovedEvent():
                        operation = "delete_thread_item"
                        await server.store.delete_thread_item(
                            thread.id,
                            event.item_id,
                            context=context,
                            turn_id=turn_id,
                        )
                        pending_items.pop(event.item_id, None)
                        handoffs.forget(event.item_id)
                    case ThreadItemReplacedEvent():
                        operation = "save_item"
                        await server.store.save_item(
                            thread.id, event.item, context=context, turn_id=turn_id
                        )
                        pending_items.pop(event.item.id, None)
                    case PersistWorkflow(item=item, replace=True):
                        operation = "save_item"
                        await server.store.save_item(
                            thread.id, item, context=context, turn_id=turn_id
                        )
                        continue
                    case PersistWorkflow(item=item):
                        operation = "add_thread_item"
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
                    operation = "check_turn_ownership"
                    await server.store.require_current_turn(thread.id, turn_id, context)
                    next_check = loop.time() + _TRANSIENT_OWNERSHIP_CHECK_INTERVAL
                operation = "browser_event"
                visible = browser_event(event, hidden_item_ids)
                if visible is not None:
                    yield visible

        # Close the event producer before committing WAITING, so no producer work
        # from this turn remains after a reviewer can claim its checkpoint.
        if approval is not None:
            operation = "pause_for_approval"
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
            log_failure("save_cancelled_turn", error, turn_id=turn_id)
        raise
    except _RejectedAgentOutput:
        await handoffs.cancel()
        raise
    except TurnSupersededError:
        raise
    except Exception as error:
        # Only the application event producer may opt into custom browser
        # text or retry. Store exceptions can contain private model state.
        if operation == "read_turn_event" and isinstance(
            error, (CustomStreamError, StreamError)
        ):
            failure = stream_error_event(error)
        else:
            state = None
            if operation in ("commit_model_reply", "pause_for_approval"):
                # A writer may have committed before losing its acknowledgement.
                try:
                    state = await server.store.load_turn_state(
                        thread.id, turn_id, context
                    )
                except Exception as read_error:
                    log_failure("reconcile_turn", read_error, turn_id=turn_id)
            log_failure(operation, error, turn_id=turn_id, state=state)
            failure = recovery_event(recovery_for(operation, error, state))
        await handoffs.cancel()
        await server.store.require_current_turn(thread.id, turn_id, context)
        yield failure
