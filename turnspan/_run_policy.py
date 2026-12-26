"""Check execution, delivery and provider-managed history before an agent sends a model request."""

from collections.abc import Iterator

from agents import (
    Agent,
    ModelResponse,
    OpenAIChatCompletionsModel,
    RunConfig,
    RunContextWrapper,
    RunHooks,
    TResponseInputItem,
)

from ._request import current_request, failure_stage
from .diagnostics import Stage
from .errors import ConfigurationError


def _declared_agents(root: Agent) -> Iterator[Agent]:
    """Walk static handoffs once, without running application callbacks."""
    pending = [root]
    seen: set[int] = set()
    while pending:
        agent = pending.pop()
        if id(agent) in seen:
            continue
        seen.add(id(agent))
        yield agent
        pending.extend(target for target in agent.handoffs if isinstance(target, Agent))


def validate_reviewed_text(root: Agent, config: RunConfig | None) -> None:
    """Reject runs that cannot possibly review the final output."""
    if config and config.output_guardrails:
        return
    for agent in _declared_agents(root):
        if agent.output_guardrails:
            return
        # A handoff callback may choose a guarded target at run time.
        # The SDK must still confirm a passed check on the actual final text.
        if any(
            not isinstance(target, Agent) and target.is_enabled is not False
            for target in agent.handoffs
        ):
            return
    raise ConfigurationError(
        "Reviewed text delivery requires an output guardrail on a final agent or in RunConfig."
    )


class RunPolicy(RunHooks):
    """Apply the same rules to static agents and runtime handoff targets."""

    def __init__(self, config: RunConfig, *, responses: bool):
        self.config = config
        self.responses = responses

    def validate(self, root: Agent) -> None:
        """Inspect declared agents without invoking dynamic handoff callbacks."""
        if self.config.input_queue is not None:
            raise ConfigurationError(
                "RunConfig.input_queue belongs to a single run. Submit each input through Server.execute."
            )
        if self.responses and (
            self.config.handoff_input_filter or self.config.nest_handoff_history
        ):
            raise ConfigurationError(
                "Filtered or nested handoffs require local model history."
            )
        if (
            self.responses
            and self.config.run_handoff_input_guardrails
            and self.config.call_model_input_filter
        ):
            raise ConfigurationError(
                "Filtered handoff guardrails require local model history."
            )
        for agent in _declared_agents(root):
            if reason := self._incompatible_setting(agent):
                raise ConfigurationError(reason)

    def _incompatible_setting(self, agent: Agent) -> str | None:
        reasoning = agent.model_settings.resolve(self.config.model_settings).reasoning
        if reasoning and reasoning.experimental and reasoning.experimental.persistent:
            return "Persistent reasoning requires a worker that can resume provider checkpoints."
        if not self.responses:
            return None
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

    async def on_llm_end(
        self, context: RunContextWrapper, agent: Agent, response: ModelResponse
    ) -> None:
        # The SDK context can include usage restored from a previous worker.
        # Record only this response, without retaining input, output or metadata.
        if scope := current_request():
            scope.model_responses += 1
            scope.input_tokens += response.usage.input_tokens
            scope.output_tokens += response.usage.output_tokens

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
            with failure_stage(Stage.VALIDATE_POLICY):
                raise ConfigurationError(reason)
