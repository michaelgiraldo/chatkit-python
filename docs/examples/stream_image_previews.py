"""Configure progressive previews for an agent with an image generation tool."""

from agents import Agent

from turnspan.agents import AgentContext, ResponseStreamConverter
from turnspan.server import Server
from turnspan.store import ThreadStore


def image_server[TContext](
    agent: Agent[AgentContext[TContext]], store: ThreadStore[TContext]
) -> Server[TContext]:
    return Server(
        agent, store=store, stream_converter=ResponseStreamConverter(partial_images=3)
    )
