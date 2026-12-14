"""Drive the Agents SDK from an admitted Turnspan turn and its model history."""

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import KW_ONLY, dataclass, field, replace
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
from openai.types.responses import ResponseInputItemParam

from ._agent_checkpoints import restore_approval_checkpoint
from ._agent_output import _CHAT_COMPLETIONS_PLACEHOLDER_ID
from ._agent_stream import (
    _CONTINUATION_ITEMS,
    _DEFAULT_RESPONSE_STREAM_CONVERTER,
    sdk_call,
    stream_agent_response,
)
from ._approval_inputs import ApprovalInputs
from ._openai_continuation import (
    ClientToolRunInput,
    _apply_browser_output,
    prepare_client_tool_run,
)
from ._request import failure_stage
from ._responses_policy import ResponsesPolicy, validate_reviewed_text
from .agent_input import InputConverter
from .agents import AgentContext, ResponseStreamConverter
from .diagnostics import Stage
from .errors import ConfigurationError, InvalidOperationError
from .events import ThreadItemAddedEvent, ThreadItemDoneEvent
from .memory import HistoryBoundary, ModelHistory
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
    delivery: Literal["streaming", "reviewed_text"] = "streaming"
    client_tool_continuation: Literal["local", "responses"] = "local"

    _responses_policy: ResponsesPolicy | None = field(
        init=False, default=None, repr=False
    )

    def __post_init__(self) -> None:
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
        self.validate_delivery(self.delivery)
        if self.memory == "responses" or self.client_tool_continuation == "responses":
            config = self.run_config or RunConfig()
            policy = ResponsesPolicy(config)
            policy.validate(self.agent)
            object.__setattr__(self, "_responses_policy", policy)
            settings = config.model_settings or ModelSettings()
            object.__setattr__(
                self,
                "run_config",
                replace(config, model_settings=replace(settings, store=True)),
            )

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
            native = prepare_client_tool_run(trigger)
            continuation = trigger.invocation.model_continuation
            if continuation is None or continuation.exchange is None:
                raise InvalidOperationError(
                    "This callback predates native model history."
                )
            exchange = continuation.exchange.model_copy(deep=True)
            _apply_browser_output(
                exchange.items, trigger.invocation.call_id, trigger.tool_call.output
            )
            if "previous_response_id" in native:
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
        self, store: ThreadStore[TContext], turn: Turn[TContext]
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
        context._client_tools_allowed = delivery == "streaming"
        context._client_tool_continuation = self.client_tool_continuation
        approval_inputs = ApprovalInputs.capture(self.agent, self.run_config)
        if isinstance(turn.input, ApprovalTurn):
            checkpoint = turn.input.checkpoint
            if checkpoint.history_boundary is None:
                raise InvalidOperationError(
                    "This approval predates native model history."
                )
            with failure_stage(Stage.VERIFY_CHECKPOINT):
                state = await restore_approval_checkpoint(
                    self.agent,
                    context,
                    checkpoint,
                    turn.input.decisions,
                    inputs=approval_inputs,
                )
            boundary = checkpoint.history_boundary
            with failure_stage(Stage.RUN_AGENT), sdk_call():
                result = Runner.run_streamed(
                    self.agent,
                    state,
                    run_config=self.run_config,
                    hooks=self._responses_policy,
                )
        else:
            if isinstance(turn.input, ClientToolTurn) and delivery != "streaming":
                raise InvalidOperationError(
                    "Reviewed text delivery cannot continue a browser tool request."
                )
            run_input, boundary = await self._new_run_input(store, turn)
            with failure_stage(Stage.RUN_AGENT), sdk_call():
                result = Runner.run_streamed(
                    self.agent,
                    context=context,
                    run_config=self.run_config,
                    hooks=self._responses_policy,
                    **run_input,
                )

        @failure_stage(Stage.NORMALIZE_MODEL_EXCHANGE)
        def native_exchange() -> ModelHistory:
            normalized = _CONTINUATION_ITEMS.validate_python(
                result.to_input_list(mode="normalized"), strict=True
            )
            response_id = None
            if self.memory == "responses":
                response_id = result.last_response_id
                if not response_id or response_id == _CHAT_COMPLETIONS_PLACEHOLDER_ID:
                    raise ValueError(
                        "Provider-managed history requires a real Responses ID."
                    )
            return boundary.exchange(normalized, response_id)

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
            )
        ) as events:
            while True:
                with failure_stage(Stage.RUN_AGENT):
                    event = await anext(events, None)
                if event is None:
                    break
                # Queued tool events can trail the final answer. Release an
                # intermediate reply before the next assistant message or pause.
                if pending_reply is not None and (
                    isinstance(event, (ApprovalRequired, ClientToolRequest))
                    or (
                        isinstance(event, (ThreadItemAddedEvent, ThreadItemDoneEvent))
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
                    yield ApprovalRequired(
                        event.checkpoint.model_copy(
                            update={"history_boundary": boundary}
                        )
                    )
                    return
                if isinstance(event, ClientToolRequest):
                    if event.model_continuation is None:
                        raise ValueError(
                            "An agent browser tool requires a native continuation."
                        )
                    continuation = event.model_continuation.model_copy(
                        update={"exchange": native_exchange()}
                    )
                    yield replace(event, model_continuation=continuation)
                    return
                yield event
        if pending_reply is not None:
            yield _CompletedModelReply(
                pending_reply,
                native_exchange(),
                finish_turn=not isinstance(turn.input, ActionPromptTurn),
            )
            return
        exchange = native_exchange()
        with failure_stage(Stage.STAGE_MODEL_EXCHANGE):
            await store.stage_model_exchange(
                turn.thread.id, turn.id, exchange, turn.context
            )
