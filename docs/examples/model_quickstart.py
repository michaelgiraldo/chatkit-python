"""Run the ChatKit demo with streamed model responses."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from agents import Agent, OpenAIResponsesModel, RunConfig
from fastapi import FastAPI, Request
from openai import AsyncOpenAI

from chatkit.agents import AgentContext, AgentResponder
from chatkit.server import ChatKitServer
from chatkit.sqlite import SQLiteThreadStore
from docs.examples.demo_app import DemoContext, create_example_app

_MODEL_INSTRUCTIONS = (
    "Send a message to stream a reply from the configured OpenAI model, "
    "then ask a follow-up in the same conversation."
)


def create_app(
    *,
    client: AsyncOpenAI | None = None,
    model: str = "gpt-6.2-sol",
    database: str | Path = "chatkit-model.db",
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        async with AsyncOpenAI() if client is None else nullcontext(client) as provider:
            store = SQLiteThreadStore[DemoContext](database)
            agent = Agent[AgentContext[DemoContext]](
                name="assistant",
                instructions="You are a helpful assistant.",
                model=OpenAIResponsesModel(model, provider),
            )
            responder = AgentResponder(
                agent, run_config=RunConfig(tracing_disabled=True)
            )
            app.state.server = ChatKitServer(store, responder=responder.bind(store))
            yield

    def get_server(request: Request) -> ChatKitServer[DemoContext]:
        return request.app.state.server

    return create_example_app(
        get_server,
        lambda _: DemoContext(),
        lifespan=lifespan,
        instructions=_MODEL_INSTRUCTIONS,
    )


app = create_app()
