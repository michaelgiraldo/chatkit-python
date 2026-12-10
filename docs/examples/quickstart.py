"""Run the local ChatKit demo without a model provider."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from functools import cache
from pathlib import Path
from uuid import uuid4

from agents import Agent, RunConfig, RunContextWrapper, function_tool
from agents.testing import ModelCall, ModelStep, assistant_message, function_call
from fastapi import FastAPI, Request

from docs.examples.demo_app import DemoContext, create_example_app
from docs.examples.demo_model import DemoModel, latest_question
from turnspan.actions import ActionConfig
from turnspan.agents import AgentContext
from turnspan.server import Server
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import (
    ActionResult,
    ReplaceWidget,
    Turn,
    WidgetActionTurn,
)
from turnspan.widgets import Button, Card, Text

_CANNED_INSTRUCTIONS = (
    "Send <code>hello</code> for a sample reply, <code>widget</code> for a button, "
    "or <code>slow</code> to try Stop. To test tool memory, send "
    "<code>remember</code>, reload, and reopen the same thread from Conversation "
    "history. Send <code>recall</code> to see the code the tool returned."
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


async def save_widget(turn: Turn[DemoContext]) -> AsyncIterator[ActionResult]:
    if isinstance(turn.input, WidgetActionTurn) and turn.input.sender is not None:
        yield ReplaceWidget(
            turn.input.sender, Card(children=[Text(value="Widget state saved.")])
        )


_SLOW_PARTS = ["The demo is streaming.", *(f" Step {i}." for i in range(1, 13))]


async def chunks(text: str) -> AsyncGenerator[str]:
    if text != "".join(_SLOW_PARTS):
        yield text
        return
    yield _SLOW_PARTS[0]
    for part in _SLOW_PARTS[1:]:
        await asyncio.sleep(_SLOW_STEP_SECONDS)
        yield part


@function_tool
async def show_widget(ctx: RunContextWrapper[AgentContext[DemoContext]]) -> str:
    """Display the interactive demo card."""
    await ctx.context.stream_widget(demo_widget().build())
    return "Card displayed."


@function_tool
async def lookup_code() -> str:
    """Look up the example's private reference code."""
    return "PINE-42"


def reply(call: ModelCall) -> ModelStep:
    question = latest_question(call).casefold()
    if question == "widget":
        return ModelStep(output=[function_call("show_widget", {}, call_id=uuid4().hex)])
    if question == "remember":
        if call.input[-1].get("type") != "function_call_output":
            return ModelStep(
                output=[function_call("lookup_code", {}, call_id=uuid4().hex)]
            )
        text = "Saved."
    elif question == "recall":
        stored = [
            i["output"] for i in call.input if i.get("type") == "function_call_output"
        ]
        text = "The code is PINE-42." if "PINE-42" in stored else "No code saved."
    elif question == "slow":
        text = "".join(_SLOW_PARTS)
    else:
        text = "Hello, world!"
    return ModelStep(output=[assistant_message(text)])


def create_app(*, database: str | Path = "chatkit-demo.db") -> FastAPI:
    @cache
    def server() -> Server[DemoContext]:
        agent = Agent[AgentContext[DemoContext]](
            name="Offline demo",
            model=DemoModel(reply, chunks),
            tools=[show_widget, lookup_code],
            tool_use_behavior={"stop_at_tool_names": ["show_widget"]},
        )
        return Server(
            agent,
            store=SQLiteThreadStore[DemoContext](database),
            run_config=RunConfig(tracing_disabled=True),
            stream_actions={_SAVE_WIDGET: save_widget},
        )

    def get_server(_: Request) -> Server[DemoContext]:
        return server()

    return create_example_app(
        get_server, lambda _: DemoContext(), instructions=_CANNED_INSTRUCTIONS
    )


app = create_app()
