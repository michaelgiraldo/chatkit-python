"""Convert action results and native SDK output into events for the turn's persistence pipeline."""

from collections.abc import AsyncIterable, AsyncIterator
from datetime import UTC, datetime

from ._recovery import public_stream_errors
from ._request import failure_stage
from ._stream import _closing_stream
from .diagnostics import Stage
from .events import (
    AssistantMessageContentPartAdded,
    AssistantMessageContentPartTextDelta,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
)
from .models import (
    AssistantMessageContent,
    AssistantMessageItem,
    StructuredInputItem,
    WidgetItem,
)
from .store import StoreItemType, ThreadStore
from .turns import (
    ReplaceWidget,
    ShowForm,
    ShowWidget,
    TextReply,
    Turn,
    WidgetActionTurn,
    WidgetBuilder,
    _ExecutionEvent,
    _RunEvent,
    _SavedWidget,
)
from .widget_models import WidgetRoot


def widget_root(widget: WidgetRoot | WidgetBuilder) -> WidgetRoot:
    return widget if isinstance(widget, WidgetRoot) else widget.build()


async def reply_events[TContext](
    events: AsyncIterator[_RunEvent],
    store: ThreadStore[TContext],
    turn: Turn[TContext],
) -> AsyncIterator[_ExecutionEvent]:
    def item_id(kind: StoreItemType) -> str:
        with failure_stage(Stage.GENERATE_ID):
            return store.generate_item_id(kind, turn.thread, turn.context)

    sender_id = (
        turn.input.sender.id
        if isinstance(turn.input, WidgetActionTurn) and turn.input.sender is not None
        else None
    )
    revision = (
        turn.input._revision if isinstance(turn.input, WidgetActionTurn) else None
    )
    async with _closing_stream(events) as source:
        async for event in source:
            match event:
                case TextReply(text=text):
                    reply = AssistantMessageItem(
                        id=item_id("message"),
                        thread_id=turn.thread.id,
                        created_at=datetime.now(UTC),
                        content=[],
                    )
                    async with _closing_stream(_text_events(reply, text)) as updates:
                        async for update in updates:
                            yield update
                case ShowForm(inputs=inputs):
                    yield ThreadItemDoneEvent(
                        item=StructuredInputItem(
                            id=item_id("task"),
                            thread_id=turn.thread.id,
                            created_at=datetime.now(UTC),
                            inputs=inputs,
                        )
                    )
                case ShowWidget(widget=widget):
                    yield ThreadItemDoneEvent(
                        item=WidgetItem(
                            id=item_id("message"),
                            thread_id=turn.thread.id,
                            created_at=datetime.now(UTC),
                            widget=widget_root(widget),
                        )
                    )
                case ReplaceWidget(item=item, widget=widget):
                    if item.id != sender_id or item.thread_id != turn.thread.id:
                        raise ValueError(
                            "A widget replacement must target the action sender."
                        )
                    root = widget_root(widget)
                    with failure_stage(Stage.REPLACE_WIDGET_IF_CURRENT):
                        saved, revision = await store.replace_widget_if_current(
                            turn.thread.id,
                            item.id,
                            root,
                            turn.context,
                            expected_revision=revision,
                            turn_id=turn.id,
                        )
                    yield _SavedWidget(saved)
                case _:
                    yield event


async def _text_events(
    reply: AssistantMessageItem,
    text: str | AsyncIterable[str],
) -> AsyncIterator[ThreadStreamEvent]:
    if isinstance(text, str):
        yield ThreadItemDoneEvent(
            item=reply.model_copy(
                update={"content": [AssistantMessageContent(text=text)]}
            )
        )
        return

    chunks = []
    async with _closing_stream(aiter(text)) as source:
        yield ThreadItemAddedEvent(item=reply)
        yield ThreadItemUpdatedEvent(
            item_id=reply.id,
            update=AssistantMessageContentPartAdded(
                content_index=0, content=AssistantMessageContent(text="")
            ),
        )
        with public_stream_errors():
            async for chunk in source:
                if chunk:
                    chunks.append(chunk)
                    yield ThreadItemUpdatedEvent(
                        item_id=reply.id,
                        update=AssistantMessageContentPartTextDelta(
                            content_index=0, delta=chunk
                        ),
                    )
    yield ThreadItemDoneEvent(
        item=reply.model_copy(
            update={"content": [AssistantMessageContent(text="".join(chunks))]}
        )
    )
