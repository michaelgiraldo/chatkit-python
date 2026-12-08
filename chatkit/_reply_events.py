"""Convert responder output into events for the turn's persistence pipeline."""

from collections.abc import AsyncIterable, AsyncIterator
from datetime import UTC, datetime

from ._stream import _closing_stream
from .events import (
    AssistantMessageContentPartAdded,
    AssistantMessageContentPartTextDelta,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
)
from .models import AssistantMessageContent, AssistantMessageItem, WidgetItem
from .store import StoreItemType, ThreadStore
from .turns import (
    ReplaceWidget,
    ResponderEvent,
    ShowWidget,
    TextReply,
    Turn,
    WidgetBuilder,
    _ExecutionEvent,
)
from .widget_models import WidgetRoot


def _root(widget: WidgetRoot | WidgetBuilder) -> WidgetRoot:
    return widget if isinstance(widget, WidgetRoot) else widget.build()


async def reply_events[TContext](
    events: AsyncIterator[ResponderEvent],
    store: ThreadStore[TContext],
    turn: Turn[TContext],
) -> AsyncIterator[_ExecutionEvent]:
    def item_id(kind: StoreItemType) -> str:
        return store.generate_item_id(kind, turn.thread, turn.context)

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
                case ShowWidget(widget=widget):
                    yield ThreadItemDoneEvent(
                        item=WidgetItem(
                            id=item_id("message"),
                            thread_id=turn.thread.id,
                            created_at=datetime.now(UTC),
                            widget=_root(widget),
                        )
                    )
                case ReplaceWidget(item=item, widget=widget):
                    yield ThreadItemReplacedEvent(
                        item=item.model_copy(update={"widget": _root(widget)})
                    )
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
