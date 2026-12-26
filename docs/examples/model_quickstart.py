"""Run the ChatKit demo with streamed model responses."""

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from agents import Agent, OpenAIResponsesModel, RunConfig
from fastapi import FastAPI, Request
from openai import AsyncOpenAI

from docs.examples.demo_app import DemoContext, create_example_app
from turnspan.agents import AgentContext
from turnspan.server import Server
from turnspan.sqlite import SQLiteThreadStore

_MODEL_INSTRUCTIONS = (
    "Send a message to stream a reply from the configured OpenAI model, "
    "then ask a follow-up in the same conversation."
)


def create_app(
    *,
    client: AsyncOpenAI | None = None,
    model: str | None = None,
    database: str | Path = "chatkit-model.db",
) -> FastAPI:
    # Only the server operator selects the model for this demo.
    model_id = model or os.getenv("TURNSPAN_DEMO_MODEL") or "gpt-6.2-sol"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        async with AsyncOpenAI() if client is None else nullcontext(client) as provider:
            store = SQLiteThreadStore[DemoContext](database)
            agent = Agent[AgentContext[DemoContext]](
                name="assistant",
                instructions="You are a helpful assistant.",
                model=OpenAIResponsesModel(model_id, provider),
            )
            app.state.server = Server(
                agent,
                store=store,
                run_config=RunConfig(tracing_disabled=True),
                rate_limit_retry_budget_seconds=5,
            )
            yield

    def get_server(request: Request) -> Server[DemoContext]:
        return request.app.state.server

    return create_example_app(
        get_server,
        lambda _: DemoContext(),
        lifespan=lifespan,
        instructions=_MODEL_INSTRUCTIONS,
    )


app = create_app()
