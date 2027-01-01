"""Drive the Agents SDK from an admitted Turnspan turn and its model history."""

from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing, nullcontext
from copy import copy
from dataclasses import KW_ONLY, dataclass, field, replace
from threading import TIMEOUT_MAX
from typing import (
    Literal,
    cast,
)

from agents import (
    Agent,
    ModelSettings,
    RunConfig,
    Runner,
)
from agents.run_input_queue import RemoteRunInputQueue
from openai.lib import rate_limit_retry_budget
from openai.types.responses import ResponseInputItemParam

from ._agent_checkpoints import restore_approval_checkpoint
from ._agent_stream import (
    _DEFAULT_RESPONSE_STREAM_CONVERTER,
    native_exchange,
    sdk_call,
    stream_agent_response,
)
from ._approval_inputs import ApprovalInputs
from ._openai_continuation import (
    ClientToolRunInput,
    prepare_client_tool_run,
)
from ._request import current_request, failure_stage
from ._run_policy import ExecutionHooks, RunPolicy, validate_reviewed_text
from .agent_input import InputConverter
from .agents import AgentContext, ResponseStreamConverter, isolate_input_guardrail
from .diagnostics import Stage
from .errors import ConfigurationError, InvalidOperationError
from .events import ThreadItemAddedEvent, ThreadItemDoneEvent, ThreadItemRemovedEvent
from .memory import HistoryBoundary
from .models import AssistantMessageItem
from .store import ThreadStore
from .turns import (
    ActionPromptTurn,
    ApprovalRequired,
    ApprovalTurn,
    ClientToolRequest,
    ClientToolTurn,
    RetryTurn,
    StructuredInputTurn,
    Turn,
    UserMessageTurn,
    WidgetActionTurn,
    _CompletedModelReply,
    _RunEvent,
)


def _count_reused_tool_call_ids(items: Sequence[object]) -> int:
    """Count distinct function call IDs seen again after a matching output."""
    calls: set[str] = set()
    completed: set[str] = set()
    reused: set[str] = set()
    for item in items:
        # Only inspect plain history data. Never coerce a custom converter's values.
        if type(item) is not dict:
            continue
        kind = item.get("type")
        call_id = item.get("call_id")
        if type(kind) is not str or type(call_id) is not str or not call_id:
            continue
        if kind == "function_call":
            if call_id in completed:
                reused.add(call_id)
            calls.add(call_id)
        elif kind == "function_call_output" and call_id in calls:
            completed.add(call_id)
    return len(reused)


@dataclass(frozen=True, slots=True)
class _AgentRuntime[TContext]:
    """Drive the SDK from admitted inputs and scoped, private model history."""

    agent: Agent[AgentContext[TContext]]
    _: KW_ONLY
    memory: Literal["local", "responses"] = "local"
    max_exchanges: int | None = None
    input_converter: Callable[[TContext], InputConverter] | None = None
    stream_converter: ResponseStreamConverter = _DEFAULT_RESPONSE_STREAM_CONVERTER
    run_config: RunConfig | None = None
    rate_limit_retry_budget_seconds: float | None = None
    delivery: Literal["streaming", "reviewed_text"] = "streaming"
    client_tool_continuation: Literal["local", "responses"] = "local"

    _policy: RunPolicy = field(init=False, repr=False)

    def __post_init__(self) -> None:
        budget = self.rate_limit_retry_budget_seconds
        if budget is not None and (
            type(budget) not in (float, int) or not 0 <= budget <= TIMEOUT_MAX
        ):
            raise ConfigurationError(
                f"rate_limit_retry_budget_seconds must be between 0 and {TIMEOUT_MAX}."
            )
        if self.delivery not in ("streaming", "reviewed_text"):
            raise ConfigurationError("Unknown delivery policy.")
        if self.memory not in ("local", "responses"):
            raise ConfigurationError("Unknown model memory policy.")
        if self.max_exchanges is not None and self.max_exchanges < 1:
            raise ConfigurationError("max_exchanges must be positive.")
        if self.client_tool_continuation not in ("local", "responses"):
            raise ConfigurationError("Unknown client tool continuation policy.")
        if self.memory == "responses" and self.max_exchanges is not None:
            raise ConfigurationError("A local exchange limit requires local memory.")
        # Snapshot the top level so a caller can reuse its RunConfig for
        # another SDK run without attaching that run's input queue to this server.
        config = replace(self.run_config) if self.run_config else RunConfig()
        if config.input_guardrails:
            config.input_guardrails = [
                isolate_input_guardrail(check) for check in config.input_guardrails
            ]
        responses = (
            self.memory == "responses" or self.client_tool_continuation == "responses"
        )
        policy = RunPolicy(config, responses=responses)
        policy.validate(self.agent)
        object.__setattr__(self, "_policy", policy)
        if responses:
            settings = config.model_settings or ModelSettings()
            config = replace(config, model_settings=replace(settings, store=True))
        object.__setattr__(self, "run_config", config)
        self.validate_delivery(self.delivery)

    def validate_delivery(
        self, delivery: Literal["streaming", "reviewed_text"]
    ) -> None:
        if delivery == "reviewed_text":
            if (
                self.memory == "responses"
                or self.client_tool_continuation == "responses"
            ):
                raise ConfigurationError(
                    "Reviewed text delivery requires local memory and local client tool continuation."
                )
            validate_reviewed_text(self.agent, self.run_config)

    def converter(self, context: TContext) -> InputConverter:
        return (
            self.input_converter(context)
            if self.input_converter is not None
            else InputConverter()
        )

    async def _new_run_input(
        self, store: ThreadStore[TContext], turn: Turn[TContext]
    ) -> tuple[ClientToolRunInput, HistoryBoundary]:
        trigger = turn.input
        new_items: list[ResponseInputItemParam]
        if isinstance(trigger, ClientToolTurn):
            if trigger.invocation.continuation_turn_id != turn.id:
                raise ValueError("The browser result belongs to another turn.")
            exchange, native = prepare_client_tool_run(trigger)
            if native is not None:
                return native, HistoryBoundary.for_input(
                    native["input"],
                    prepend=exchange.items,
                    resets_history=exchange.resets_history,
                )
            new_items = cast(list[ResponseInputItemParam], exchange.items)
            if exchange.resets_history:
                return {"input": new_items}, HistoryBoundary(resets_history=True)
        else:
            if isinstance(trigger, ActionPromptTurn):
                new_items = [{"role": "user", "content": trigger.text}]
            elif isinstance(trigger, RetryTurn):
                new_items = trigger.model_input
            else:
                if isinstance(trigger, UserMessageTurn):
                    item = trigger.message
                elif isinstance(trigger, StructuredInputTurn):
                    item = trigger.item
                else:
                    raise InvalidOperationError("Expected an agent input.")
                with failure_stage(Stage.CONVERT_INPUT):
                    new_items = await self.converter(turn.context).convert(item)
            if self.memory == "responses":
                with failure_stage(Stage.LOAD_MODEL_HISTORY):
                    parent = await store.load_model_history(
                        turn.thread.id, turn.id, turn.context, max_exchanges=0
                    )
                if parent.response_id is not None:
                    return {
                        "input": new_items,
                        "previous_response_id": parent.response_id,
                    }, HistoryBoundary()

        with failure_stage(Stage.LOAD_MODEL_HISTORY):
            parent = await store.load_model_history(
                turn.thread.id, turn.id, turn.context, max_exchanges=self.max_exchanges
            )
        previous = cast(list[ResponseInputItemParam], parent.items)
        return {"input": previous + new_items}, HistoryBoundary.for_input(previous)

    async def respond(
        self,
        store: ThreadStore[TContext],
        turn: Turn[TContext],
        *,
        queue: RemoteRunInputQueue | None = None,
    ) -> AsyncGenerator[_RunEvent]:
        if isinstance(turn.input, WidgetActionTurn):
            raise InvalidOperationError(
                "Configure an application widget action handler."
            )
        delivery = (
            turn.input.checkpoint.delivery
            if isinstance(turn.input, ApprovalTurn)
            else self.delivery
        )
        context = AgentContext[TContext](
            thread=turn.thread,
            store=store,
            request_context=turn.context,
            resume_from=None,
        )
        context._turn_id = turn.id
        context._client_tools_allowed = delivery == "streaming"
        context._client_tool_continuation = self.client_tool_continuation
        # The SDK isolates converted strings and handoff histories. A Turnspan
        # run starts with a list, which sibling SDK checks otherwise share.
        agent = self.agent
        if agent.input_guardrails:
            agent = copy(agent)
            agent.input_guardrails = [
                isolate_input_guardrail(check) for check in agent.input_guardrails
            ]
        approval_inputs = ApprovalInputs.capture(agent, self.run_config)
        policy = self._policy
        previous_response_id = None
        run_context = context
        if isinstance(turn.input, ApprovalTurn):
            checkpoint = turn.input.checkpoint
            if checkpoint.history_boundary is None:
                raise InvalidOperationError(
                    "This approval predates native model history."
                )
            with failure_stage(Stage.VERIFY_CHECKPOINT):
                sdk_input = await restore_approval_checkpoint(
                    agent,
                    context,
                    checkpoint,
                    turn.input.decisions,
                    inputs=approval_inputs,
                )
            boundary = checkpoint.history_boundary
            # The restored state already carries the reconstructed context.
            run_context = None
        else:
            if isinstance(turn.input, ClientToolTurn) and delivery != "streaming":
                raise InvalidOperationError(
                    "Reviewed text delivery cannot continue a browser tool request."
                )
            run_input, boundary = await self._new_run_input(store, turn)
            sdk_input = run_input["input"]
            previous_response_id = run_input.get("previous_response_id")
            if not policy.responses and previous_response_id is not None:
                # A saved Responses callback can outlive the worker's defaults.
                # Check this run without enabling storage for future local turns.
                with failure_stage(Stage.VALIDATE_POLICY):
                    policy = RunPolicy(policy.config, responses=True)
                    policy.validate(self.agent)
            # A repeated pair may be a correction. Observe the local replay
            # before SDK normalization without changing the model input.
            if previous_response_id is None and (scope := current_request()):
                scope.reused_tool_call_id_count = _count_reused_tool_call_ids(sdk_input)

        hooks = ExecutionHooks(policy, store, turn.thread.id, turn.id, turn.context)
        if isinstance(turn.input, ApprovalTurn):
            # A restored run can resume a nested agent directly, without an
            # initial model request or a second outer tool-start callback.
            with sdk_call():
                await hooks.require_running()

        config = self.run_config
        if queue is not None:
            assert config is not None
            config = replace(config, input_queue=queue)
        # Reserve one consumer before the SDK starts. Close it before committing
        # a final reply or making an approval or client tool externally actionable.
        pause: ApprovalRequired | ClientToolRequest | None = None
        async with queue.consumer() if queue is not None else nullcontext():
            # run_streamed creates the SDK task here. It inherits the deadline.
            # Reset the caller's context before any browser event can be yielded.
            budget = self.rate_limit_retry_budget_seconds
            with (
                failure_stage(Stage.RUN_AGENT),
                sdk_call(),
                rate_limit_retry_budget(budget)
                if budget is not None
                else nullcontext(),
            ):
                result = Runner.run_streamed(
                    agent,
                    input=sdk_input,
                    context=run_context,
                    previous_response_id=previous_response_id,
                    run_config=config,
                    hooks=hooks,
                )

            pending_reply: AssistantMessageItem | None = None
            async with aclosing(
                stream_agent_response(
                    context,
                    result,
                    converter=self.stream_converter,
                    delivery=delivery,
                    turn_id=turn.id,
                    approval_inputs=approval_inputs,
                    resuming=isinstance(turn.input, ApprovalTurn),
                    boundary=boundary,
                    memory=self.memory,
                )
            ) as events:
                while True:
                    with failure_stage(Stage.RUN_AGENT):
                        event = await anext(events, None)
                        if context._effect_failure is not None:
                            raise context._effect_failure
                    if event is None:
                        break
                    if (
                        isinstance(event, ThreadItemRemovedEvent)
                        and pending_reply is not None
                        and event.item_id == pending_reply.id
                    ):
                        pending_reply = None
                    # Queued tool events can trail the final answer. Release an
                    # intermediate reply before the next assistant message or pause.
                    if pending_reply is not None and (
                        isinstance(event, (ApprovalRequired, ClientToolRequest))
                        or (
                            isinstance(
                                event, (ThreadItemAddedEvent, ThreadItemDoneEvent)
                            )
                            and isinstance(event.item, AssistantMessageItem)
                        )
                    ):
                        yield ThreadItemDoneEvent(item=pending_reply)
                        pending_reply = None
                    if isinstance(event, ThreadItemDoneEvent) and isinstance(
                        event.item, AssistantMessageItem
                    ):
                        pending_reply = event.item
                        continue
                    if isinstance(event, ApprovalRequired):
                        pause = ApprovalRequired(
                            event.checkpoint.model_copy(
                                update={"history_boundary": boundary}
                            )
                        )
                        break
                    if isinstance(event, ClientToolRequest):
                        if event.model_continuation is None:
                            raise ValueError(
                                "An agent browser tool requires a native continuation."
                            )
                        pause = event
                        break
                    yield event
        if pause is not None:
            yield pause
            return
        exchange = native_exchange(result, boundary, self.memory)
        if pending_reply is not None:
            yield _CompletedModelReply(pending_reply, exchange)
            return
        with failure_stage(Stage.STAGE_MODEL_EXCHANGE):
            await store.stage_model_exchange(
                turn.thread.id, turn.id, exchange, turn.context
            )
