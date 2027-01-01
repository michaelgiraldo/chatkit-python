"""Admit a single correction into the SDK queue for a running turn."""

from typing import TYPE_CHECKING

from agents import UserError

from ._admission import _build_user_message_item
from ._request import failure_stage, storage_stage
from .diagnostics import Stage
from .errors import ConflictError, InvalidOperationError
from .models import InferenceOptions, UserMessageInput, UserMessageTextContent
from .store import LiveInputStore

if TYPE_CHECKING:
    from .server import Server


def _validate(value: str, limit: int) -> str:
    if isinstance(value, str) and len(value) <= limit and value.strip():
        try:
            if len(value.encode()) <= limit:
                return value
        except UnicodeEncodeError:
            pass
    raise InvalidOperationError(f"Expected nonblank UTF-8 text up to {limit} bytes.")


def _single_text(items: object) -> str:
    # Never silently drop a converter's instructions, media or extra context.
    match items:
        case [{"role": "user", "content": content, **extra}] if not extra or extra == {
            "type": "message"
        }:
            match content:
                case str(value):
                    return _validate(value, 65536)
                case [{"type": "input_text", "text": str(value), **other}] if not other:
                    return _validate(value, 65536)
    raise InvalidOperationError("Live input requires a single user text message.")


async def steer_turn[TContext](
    server: Server[TContext],
    store: LiveInputStore[TContext],
    thread_id: str,
    turn_id: str,
    text: str,
    context: TContext,
    message_id: str,
) -> str:
    _validate(message_id, 128)
    _validate(text, 65536)
    thread = await server._load_active_thread(thread_id, context)
    with storage_stage(Stage.CHECK_TURN_OWNERSHIP):
        await server.store.require_running_turn(thread_id, turn_id, context)
    item, _ = await _build_user_message_item(
        server,
        UserMessageInput(
            content=[UserMessageTextContent(text=text)],
            attachments=[],
            inference_options=InferenceOptions(),
        ),
        thread,
        context,
    )
    with failure_stage(Stage.CONVERT_INPUT):
        if item.quoted_text is not None or item.inference_options != InferenceOptions():
            raise InvalidOperationError(
                "Live input cannot change the run settings or quote a message."
            )
        value = _single_text(await server._runtime.converter(context).convert(item))

    with storage_stage(Stage.STEER):
        queue = store.live_input_queue(thread_id, turn_id, context, producer=True)
        # The SDK can leave a tail of pending messages if the run completes
        # during enqueue. They belong to this attempt only, never its successor.
        try:
            if not (await queue.inspect_recovery()).active:
                raise ConflictError("The turn is not accepting live input.")
            return await queue.steer(value, message_id=message_id)
        except UserError:
            # Queue limits, conflicting IDs and uncertain writes use the same
            # SDK exception. Never claim a write definitely failed.
            raise ConflictError(
                "Cannot confirm live input. Reconcile the original message ID."
            ) from None
