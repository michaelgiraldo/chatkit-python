import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import FastAPI

from chatkit.actions import ActionConfig
from chatkit.events import (
    AssistantMessageContentPartAdded,
    AssistantMessageContentPartTextDelta,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
)
from chatkit.models import (
    AssistantMessageContent,
    AssistantMessageItem,
    UserMessageTextContent,
    WidgetItem,
)
from chatkit.server import ChatKitServer
from chatkit.turns import RetryTurn, Turn, UserMessageTurn, WidgetActionTurn
from chatkit.widget_models import WidgetRoot
from chatkit.widgets import Button, Card, Text
from docs.examples.demo_app import create_example_app
from docs.examples.in_memory_thread_store import Context, InMemoryThreadStore

_CANNED_INSTRUCTIONS = (
    "Try <code>hello</code> for a sample reply, <code>widget</code> for a button, "
    "or <code>slow</code> to test Stop. After reloading, reopen your thread from "
    "Conversation history."
)
_SAVE_WIDGET = "demo.save_widget"
_SLOW_STEP_SECONDS = 1


def demo_widget(*, saved: bool = False) -> WidgetRoot:
    if saved:
        return Card(children=[Text(value="Widget state saved.")]).build()
    return Card(
        children=[
            Text(value="Try a server-side widget action."),
            Button(
                label="Save demo state",
                onClickAction=ActionConfig(type=_SAVE_WIDGET),
            ),
        ],
    ).build()


class MyChatKitServer(ChatKitServer[Context]):
    async def respond(self, turn: Turn[Context]) -> AsyncIterator[ThreadStreamEvent]:
        if isinstance(turn.input, WidgetActionTurn):
            action, sender = turn.input.action, turn.input.sender
            if action.type == _SAVE_WIDGET and sender is not None:
                yield ThreadItemReplacedEvent(
                    item=sender.model_copy(update={"widget": demo_widget(saved=True)})
                )
            return

        parts = (
            turn.input.message.content
            if isinstance(turn.input, (UserMessageTurn, RetryTurn))
            else []
        )
        prompt = (
            ""
            .join(
                part.text for part in parts if isinstance(part, UserMessageTextContent)
            )
            .strip()
            .casefold()
        )
        fields = {
            "id": self.store.generate_item_id("message", turn.thread, turn.context),
            "thread_id": turn.thread.id,
            "created_at": datetime.now(UTC),
        }

        if prompt == "widget":
            yield ThreadItemDoneEvent(item=WidgetItem(widget=demo_widget(), **fields))
            return

        if prompt == "slow":
            reply = AssistantMessageItem(content=[], **fields)
            yield ThreadItemAddedEvent(item=reply)
            yield ThreadItemUpdatedEvent(
                item_id=reply.id,
                update=AssistantMessageContentPartAdded(
                    content_index=0, content=AssistantMessageContent(text="")
                ),
            )
            text = "The demo is streaming."
            yield ThreadItemUpdatedEvent(
                item_id=reply.id,
                update=AssistantMessageContentPartTextDelta(
                    content_index=0, delta=text
                ),
            )
            for step in range(1, 13):
                await asyncio.sleep(_SLOW_STEP_SECONDS)
                chunk = f" Step {step}."
                text += chunk
                yield ThreadItemUpdatedEvent(
                    item_id=reply.id,
                    update=AssistantMessageContentPartTextDelta(
                        content_index=0, delta=chunk
                    ),
                )
            yield ThreadItemDoneEvent(
                item=reply.model_copy(
                    update={"content": [AssistantMessageContent(text=text)]}
                )
            )
            return

        yield ThreadItemDoneEvent(
            item=AssistantMessageItem(
                content=[AssistantMessageContent(text="Hello, world!")],
                **fields,
            ),
        )


def create_app() -> FastAPI:
    server = MyChatKitServer(InMemoryThreadStore(), streaming_actions=True)
    return create_example_app(
        lambda _: server, lambda _: {}, instructions=_CANNED_INSTRUCTIONS
    )


app = create_app()
