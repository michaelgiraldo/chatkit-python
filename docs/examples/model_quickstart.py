"""Run the ChatKit demo with streamed model responses."""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, nullcontext

from agents import Agent, OpenAIResponsesModel, RunConfig, Runner
from fastapi import FastAPI, Request
from openai import AsyncOpenAI

from chatkit.agent_input import simple_to_agent_input
from chatkit.agents import AgentContext, stream_agent_response
from chatkit.server import ChatKitServer
from chatkit.turns import ResponderEvent, Turn
from docs.examples.demo_app import create_example_app
from docs.examples.in_memory_thread_store import Context, InMemoryThreadStore

_MODEL_INSTRUCTIONS = (
    "Send a message to stream a reply from the configured OpenAI model, "
    "then ask a follow-up in the same conversation."
)


class ModelChatKitServer(ChatKitServer[Context]):
    def __init__(self, client: AsyncOpenAI, model: str) -> None:
        super().__init__(InMemoryThreadStore())
        self.agent = Agent[AgentContext[Context]](
            name="assistant",
            instructions="You are a helpful assistant.",
            model=OpenAIResponsesModel(model, client),
        )

    async def respond(self, turn: Turn[Context]) -> AsyncIterator[ResponderEvent]:
        page = await self.store.load_thread_items(
            turn.thread.id,
            after=None,
            limit=20,
            order="desc",
            context=turn.context,
        )
        # The store returns newest first. The model needs chronological order.
        messages = await simple_to_agent_input(list(reversed(page.data)))
        agent_context = AgentContext(
            thread=turn.thread,
            store=self.store,
            request_context=turn.context,
            resume_from=None,
        )
        run = Runner.run_streamed(
            self.agent,
            messages,
            context=agent_context,
            run_config=RunConfig(tracing_disabled=True),
        )
        async with aclosing(stream_agent_response(agent_context, run)) as events:
            async for event in events:
                yield event


def create_app(
    *, client: AsyncOpenAI | None = None, model: str = "gpt-6.2-sol"
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        async with AsyncOpenAI() if client is None else nullcontext(client) as provider:
            app.state.server = ModelChatKitServer(provider, model)
            yield

    def get_server(request: Request) -> ModelChatKitServer:
        return request.app.state.server

    return create_example_app(
        get_server,
        lambda _: {},
        lifespan=lifespan,
        instructions=_MODEL_INSTRUCTIONS,
    )


app = create_app()
