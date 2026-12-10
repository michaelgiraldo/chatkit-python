"""Validate provider-managed history before an agent sends a model request."""

from agents import (
    Agent,
    OpenAIChatCompletionsModel,
    RunConfig,
    RunContextWrapper,
    RunHooks,
    TResponseInputItem,
)

from .errors import ErrorCode, StreamError
from .logger import logger


class ResponsesPolicy(RunHooks):
    def __init__(self, config: RunConfig):
        self.config = config

    def validate(self, root: Agent) -> None:
        """Inspect declared agents without invoking dynamic handoff callbacks."""
        if self.config.handoff_input_filter or self.config.nest_handoff_history:
            raise ValueError("Filtered or nested handoffs require local model history.")
        if (
            self.config.run_handoff_input_guardrails
            and self.config.call_model_input_filter
        ):
            raise ValueError("Filtered handoff guardrails require local model history.")
        pending = [root]
        seen = set()
        while pending:
            agent = pending.pop()
            if id(agent) in seen:
                continue
            seen.add(id(agent))
            if reason := self._incompatible_setting(agent):
                raise ValueError(reason)
            pending.extend(
                target for target in agent.handoffs if isinstance(target, Agent)
            )

    def _incompatible_setting(self, agent: Agent) -> str | None:
        if agent.output_guardrails or self.config.output_guardrails:
            return "Output guardrails require local model history."
        if isinstance(self.config.model or agent.model, OpenAIChatCompletionsModel):
            return "Provider-managed history requires a Responses model."
        global_store = (
            self.config.model_settings.store if self.config.model_settings else None
        )
        if global_store is False or (
            global_store is None and agent.model_settings.store is False
        ):
            return "Provider-managed history requires response storage."
        for target in agent.handoffs:
            if not isinstance(target, Agent) and (
                target.input_filter or target.nest_handoff_history
            ):
                return "Filtered or nested handoffs require local model history."
        return None

    async def on_llm_start(
        self,
        context: RunContextWrapper,
        agent: Agent,
        system_prompt: str | None,
        input_items: list[TResponseInputItem],
    ) -> None:
        # A custom handoff chooses its target at runtime. Check it before its
        # first model request, even on a thread with no provider parent yet.
        if reason := self._incompatible_setting(agent):
            logger.error("%s", reason)
            raise StreamError(ErrorCode.STREAM_ERROR)
