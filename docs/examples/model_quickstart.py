"""Run the ChatKit demo with streamed model responses."""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, nullcontext

from agents import Agent, OpenAIResponsesModel, RunConfig, Runner
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from openai import AsyncOpenAI

from chatkit.agent_input import simple_to_agent_input
from chatkit.agents import AgentContext, stream_agent_response
from chatkit.fastapi import process_request
from chatkit.server import ChatKitServer
from chatkit.turns import ResponderEvent, Turn
from docs.examples.in_memory_thread_store import Context, InMemoryThreadStore
from docs.examples.quickstart import demo_page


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

    app = FastAPI(lifespan=lifespan)

    @app.get("/")
    async def index() -> HTMLResponse:
        return demo_page(model_backed=True)

    @app.post("/chatkit")
    async def chatkit(request: Request) -> Response:
        return await process_request(app.state.server, request, context={})

    return app


app = create_app()
