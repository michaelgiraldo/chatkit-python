"""A deterministic Agents SDK model for the offline browser and transport examples."""

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

from agents import Model
from agents.items import ModelResponse, TResponseStreamEvent
from agents.testing import ModelCall, ModelStep, ScriptedModel


def latest_question(call: ModelCall) -> str:
    for item in reversed(call.input):
        if item.get("role") == "user":
            content = item["content"]
            if isinstance(content, str):
                return content
            return "".join(
                part["text"] for part in content if part.get("type") == "input_text"
            )
    return ""


class DemoModel(Model):
    """Create a fresh script for each model call, including concurrent requests."""

    def __init__(
        self,
        reply: Callable[[ModelCall], ModelStep],
        chunks: Callable[[str], AsyncGenerator[str]],
    ):
        self.reply = reply
        self.chunks = chunks

    async def get_response(self, *args, **kwargs) -> ModelResponse:
        return await ScriptedModel([ModelStep.respond(self.reply)]).get_response(
            *args, **kwargs
        )

    async def stream_response(
        self, *args, **kwargs
    ) -> AsyncGenerator[TResponseStreamEvent]:
        model = ScriptedModel([ModelStep.respond(self.reply)])
        async for event in model.stream_response(*args, **kwargs):
            if event.type == "response.output_text.delta":
                async with aclosing(self.chunks(event.delta)) as chunks:
                    async for chunk in chunks:
                        yield event.model_copy(update={"delta": chunk})
            else:
                yield event
