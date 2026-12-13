"""Track browser callbacks registered during one turn stream."""

import asyncio

from ._tasks import settle_task, wait_for_task
from .diagnostics import Stage
from .errors import NotFoundError, TurnSupersededError, UnsupportedOperationError
from .logger import log_failure
from .store import ClientToolThreadStore, ThreadStore
from .turns import ClientToolInvocation, ClientToolRequest


def require_client_tool_store[TContext](
    store: ThreadStore[TContext],
) -> ClientToolThreadStore[TContext]:
    if not isinstance(store, ClientToolThreadStore):
        raise UnsupportedOperationError(
            "Client tool callbacks require a ClientToolThreadStore."
        )
    return store


class _ClientToolHandoffs[TContext]:
    def __init__(
        self,
        store: ThreadStore[TContext],
        thread_id: str,
        turn_id: str,
        context: TContext,
    ) -> None:
        self._store = store
        self._thread_id = thread_id
        self._turn_id = turn_id
        self._context = context
        self._issued: set[str] = set()

    async def register(self, request: ClientToolRequest) -> None:
        store = require_client_tool_store(self._store)
        invocation = ClientToolInvocation(
            item_id=request.item.id,
            thread_id=self._thread_id,
            turn_id=self._turn_id,
            call_id=request.call_id,
            model_continuation=request.model_continuation,
        )

        async def persist() -> None:
            await store.register_client_tool_call(
                self._thread_id, request.item, invocation, self._context
            )
            self._issued.add(request.item.id)

        # Settle registration before disconnect cleanup decides what to cancel.
        registration = asyncio.create_task(
            persist(), name="chatkit-client-tool-register"
        )
        try:
            await wait_for_task(registration)
        except asyncio.CancelledError:
            try:
                await settle_task(registration)
            except NotFoundError, TurnSupersededError:
                pass
            except Exception as error:
                log_failure(
                    Stage.REGISTER_CLIENT_TOOL_CALL, error, turn_id=self._turn_id
                )
            raise

    def forget(self, item_id: str) -> None:
        self._issued.discard(item_id)

    async def cancel(self) -> None:
        if not self._issued:
            return
        store = require_client_tool_store(self._store)
        for item_id in self._issued.copy():
            try:
                await store.cancel_client_tool_call(
                    self._thread_id, item_id, self._context, turn_id=self._turn_id
                )
            except NotFoundError, TurnSupersededError:
                # A deleted or superseded turn must stop delivering events.
                raise
            except Exception as error:
                # Turn finalization also cancels callbacks. Preserve the browser
                # error or disconnect that initiated this best-effort cleanup.
                log_failure(Stage.CANCEL_CLIENT_TOOL_CALL, error, turn_id=self._turn_id)
            else:
                self._issued.discard(item_id)
