"""Run the local ChatKit demo without a model provider."""

import asyncio
from collections.abc import AsyncIterator
from functools import cache
from pathlib import Path

from fastapi import FastAPI, Request

from chatkit.actions import ActionConfig
from chatkit.models import UserMessageTextContent
from chatkit.server import ChatKitServer
from chatkit.sqlite import SQLiteThreadStore
from chatkit.turns import (
    ReplaceWidget,
    ResponderEvent,
    RetryTurn,
    ShowWidget,
    TextReply,
    Turn,
    UserMessageTurn,
    WidgetActionTurn,
)
from chatkit.widgets import Button, Card, Text
from docs.examples.demo_app import DemoContext, create_example_app

_CANNED_INSTRUCTIONS = (
    "Try <code>hello</code> for a sample reply, <code>widget</code> for a button, "
    "or <code>slow</code> to test Stop. After reloading, reopen your thread from "
    "Conversation history."
)
_SAVE_WIDGET = "demo.save_widget"
_SLOW_STEP_SECONDS = 1


def demo_widget() -> Card:
    return Card(
        children=[
            Text(value="Try a server-side widget action."),
            Button(
                label="Save demo state",
                onClickAction=ActionConfig(type=_SAVE_WIDGET),
            ),
        ],
    )


async def save_widget(turn: Turn[DemoContext]) -> AsyncIterator[ResponderEvent]:
    if isinstance(turn.input, WidgetActionTurn) and turn.input.sender is not None:
        yield ReplaceWidget(
            turn.input.sender, Card(children=[Text(value="Widget state saved.")])
        )


async def slow_reply() -> AsyncIterator[str]:
    yield "The demo is streaming."
    for step in range(1, 13):
        await asyncio.sleep(_SLOW_STEP_SECONDS)
        yield f" Step {step}."


async def respond(turn: Turn[DemoContext]) -> AsyncIterator[ResponderEvent]:
    if not isinstance(turn.input, (UserMessageTurn, RetryTurn)):
        return
    prompt = (
        ""
        .join(
            part.text
            for part in turn.input.message.content
            if isinstance(part, UserMessageTextContent)
        )
        .strip()
        .casefold()
    )

    match prompt:
        case "widget":
            yield ShowWidget(demo_widget())
        case "slow":
            yield TextReply(slow_reply())
        case _:
            yield TextReply("Hello, world!")


def create_app(*, database: str | Path = "chatkit-demo.db") -> FastAPI:
    @cache
    def server() -> ChatKitServer[DemoContext]:
        return ChatKitServer(
            SQLiteThreadStore[DemoContext](database),
            responder=respond,
            stream_actions={_SAVE_WIDGET: save_widget},
        )

    def get_server(_: Request) -> ChatKitServer[DemoContext]:
        return server()

    return create_example_app(
        get_server, lambda _: DemoContext(), instructions=_CANNED_INSTRUCTIONS
    )


app = create_app()
