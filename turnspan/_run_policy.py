"""Validate agent configuration and authorize work inside one SDK run."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from agents import (
    Agent,
    AgentsException,
    ModelResponse,
    ModelSettings,
    OpenAIChatCompletionsModel,
    RunConfig,
    RunContextWrapper,
    RunHooks,
    Tool,
    TResponseInputItem,
)

from ._request import current_request, failure_stage, storage_stage
from .agents import AgentContext
from .diagnostics import Stage
from .errors import ConfigurationError
from .store import ThreadStore


def _invalid_override(settings: ModelSettings) -> str | None:
    """Protect the validated request from late SDK keyword and JSON merges."""
    args = settings.extra_args
    if args is not None and not isinstance(args, Mapping):
        return "ModelSettings.extra_args must be a mapping."
    for fields in (args, settings.extra_body, args.get("extra_body") if args else None):
        if fields is None:
            continue
        if not isinstance(fields, Mapping):
            return "ModelSettings.extra_body must be a mapping."
        for field in ("store", "reasoning", "tool_choice"):
            if field in fields:
                return (
                    f"Set ModelSettings.{field} directly so Turnspan can validate it."
                )
        for field in ("model", "instructions", "tools"):
            if field in fields:
                return f"Configure {field} on the agent instead of using ModelSettings overrides."
        for field in (
            "input",
            "messages",
            "conversation",
            "previous_response_id",
            "stream",
        ):
            if field in fields:
                return f"Turnspan controls {field}. Remove it from ModelSettings overrides."
        if fields.get("background") is not None and fields["background"] is not False:
            return "ModelSettings cannot start background work outside the active turn."
    return None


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


@dataclass(frozen=True, slots=True)
class RunPolicy:
    """Apply the same rules to static agents and runtime handoff targets."""

    config: RunConfig
    responses: bool

    def validate(self, root: Agent) -> None:
        """Inspect declared agents without invoking dynamic handoff callbacks."""
        if self.config.input_queue is not None:
            raise ConfigurationError(
                "RunConfig.input_queue belongs to a single run. Use Server(live_input=True) for turn-scoped queues."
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
            if reason := self.incompatible_setting(agent):
                raise ConfigurationError(reason)

    def incompatible_setting(self, agent: Agent) -> str | None:
        settings = agent.model_settings.resolve(self.config.model_settings)
        if reason := _invalid_override(settings):
            return reason
        reasoning = settings.reasoning
        if reasoning and reasoning.experimental and reasoning.experimental.persistent:
            return "Persistent reasoning requires a worker that can resume provider checkpoints."
        if not self.responses:
            return None
        if agent.output_guardrails or self.config.output_guardrails:
            return "Output guardrails require local model history."
        if isinstance(self.config.model or agent.model, OpenAIChatCompletionsModel):
            return "Provider-managed history requires a Responses model."
        if settings.store is False:
            return "Provider-managed history requires response storage."
        for target in agent.handoffs:
            if not isinstance(target, Agent) and (
                target.input_filter or target.nest_handoff_history
            ):
                return "Filtered or nested handoffs require local model history."
        return None


class DispatchDenied(AgentsException):
    """Carry the ownership failure through SDK tool dispatch without disclosing it."""

    def __init__(self, error: Exception):
        super().__init__("The turn could not authorize this operation.")
        self.error = error


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class ExecutionHooks[TContext](RunHooks[AgentContext[TContext]]):
    """Bind the admitted owner to exactly one run, including SDK handoffs."""

    policy: RunPolicy
    store: ThreadStore[TContext]
    thread_id: str
    turn_id: str
    request_context: TContext

    async def require_running(self, *, starting_tool: bool = False) -> None:
        try:
            with storage_stage(Stage.CHECK_TURN_OWNERSHIP):
                await self.store.require_running_turn(
                    self.thread_id,
                    self.turn_id,
                    self.request_context,
                    starting_tool=starting_tool,
                )
        except Exception as error:
            # SDK 0.30 wraps raw tool-hook errors in UserError, including their
            # message. Preserve our stage and silent supersession semantics.
            raise DispatchDenied(error) from None

    async def on_tool_start(
        self, context: RunContextWrapper, agent: Agent, tool: Tool
    ) -> None:
        await self.require_running(starting_tool=True)

    async def on_tool_end(
        self,
        context: RunContextWrapper[AgentContext[TContext]],
        agent: Agent,
        tool: Tool,
        result: object,
    ) -> None:
        if error := context.context._effect_failure:
            raise DispatchDenied(error)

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
        if error := context.context._effect_failure:
            raise DispatchDenied(error)
        await self.require_running()
        # A custom handoff chooses its target at runtime. Check it before its
        # first model request, even on a thread with no provider parent yet.
        if reason := self.policy.incompatible_setting(agent):
            with failure_stage(Stage.VALIDATE_POLICY):
                raise ConfigurationError(reason)
