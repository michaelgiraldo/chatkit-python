"""Typed inputs and outcomes for a server turn."""

from collections.abc import AsyncIterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol

from openai.types.responses import ResponseInputItemParam
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .actions import IncomingAction
from .events import (
    ClientEffectEvent,
    ProgressUpdateEvent,
    ThreadStreamEvent,
    ThreadUpdatedEvent,
)
from .memory import HistoryBoundary, ModelHistory
from .models import (
    AssistantMessageItem,
    ClientToolCallItem,
    StructuredInput,
    StructuredInputItem,
    ThreadMetadata,
    UserMessageItem,
    WidgetItem,
    WorkflowItem,
)
from .widget_models import WidgetRoot


@dataclass(frozen=True, slots=True)
class TextReply:
    """Send a complete reply or stream text from one async iterable."""

    text: str | AsyncIterable[str]


class WidgetBuilder(Protocol):
    """A typed builder capable of producing a canonical widget root."""

    def build(self) -> WidgetRoot: ...


@dataclass(frozen=True, slots=True)
class ShowForm:
    """Publish a structured form whose answer will become native input."""

    inputs: list[StructuredInput]


@dataclass(frozen=True, slots=True)
class ShowWidget:
    """Save and show a new widget in the turn's thread."""

    widget: WidgetRoot | WidgetBuilder


@dataclass(frozen=True, slots=True)
class ReplaceWidget:
    """Replace a widget already saved in the turn's thread."""

    item: WidgetItem
    widget: WidgetRoot | WidgetBuilder


@dataclass(frozen=True, slots=True)
class PreviewWidget:
    """Replace the sender widget in this browser without changing its saved value."""

    item: WidgetItem
    widget: WidgetRoot | WidgetBuilder


@dataclass(frozen=True, slots=True)
class _SavedWidget:
    """A revision-checked widget replacement ready to publish."""

    item: WidgetItem


@dataclass(frozen=True, slots=True)
class PersistWorkflow:
    """Save still-open workflow progress without sending a browser event."""

    item: WorkflowItem
    replace: bool


class ClientToolContinuation(BaseModel):
    """Versioned private continuation interpreted by the originating adapter."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    adapter: str = Field(min_length=1)
    version: int = Field(ge=1, strict=True)
    payload: str = Field(min_length=1, repr=False)
    exchange: ModelHistory | None = Field(default=None, repr=False)


class ClientToolInvocation(BaseModel):
    """Private execution record stored separately from the browser item."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    item_id: str
    thread_id: str
    turn_id: str
    call_id: str = Field(min_length=1)
    model_continuation: ClientToolContinuation | None = Field(default=None, repr=False)
    continuation_turn_id: str | None = None


@dataclass(frozen=True, slots=True)
class ClientToolRequest:
    """Ask the server to register a browser item and its private invocation."""

    item: ClientToolCallItem
    call_id: str
    model_continuation: ClientToolContinuation | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class ToolReview:
    """Private input for an application's pending tool call formatter.

    arguments is the submitted text. effective_arguments is the SDK's
    detached preview of Python values, including conversions and defaults,
    or None when unavailable. Both can contain sensitive data. For hosted
    MCP calls, use mcp_server_label to distinguish servers. Only display
    an approved summary.
    """

    agent_name: str
    tool_name: str | None
    tool_namespace: str | None
    arguments: str | None
    mcp_server_label: str | None = None
    effective_arguments: dict[str, Any] | None = None


class ApprovalCheckpoint(BaseModel):
    """Server-side record for a paused Agents SDK run."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    sdk_version: str = Field(min_length=1)
    payload: str = Field(min_length=1, repr=False)
    pending_review_ids: tuple[Annotated[str, Field(min_length=1)], ...] = Field(
        min_length=1
    )
    review_binding: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)
    delivery: Literal["streaming", "reviewed_text"]
    history_boundary: HistoryBoundary | None = Field(default=None, repr=False)
    input_binding: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", repr=False
    )

    argument_binding: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", repr=False
    )

    @field_validator("pending_review_ids")
    @classmethod
    def _require_distinct_review_ids(
        cls, review_ids: tuple[str, ...]
    ) -> tuple[str, ...]:
        if len(set(review_ids)) != len(review_ids):
            raise ValueError("Pending review IDs must be distinct.")
        return review_ids


@dataclass(frozen=True, slots=True)
class ApprovalRequired:
    """Private run checkpoint awaiting application review."""

    checkpoint: ApprovalCheckpoint = field(repr=False)


class _RejectedAgentOutput(Exception):
    """A stopped SDK run and the browser items it has already shown."""

    def __init__(self, reason: Exception, item_ids: set[str]) -> None:
        super().__init__("Agent guardrail stopped the turn")
        self.reason = reason
        self.item_ids = tuple(sorted(item_ids))


@dataclass(frozen=True, slots=True)
class _CompletedModelReply:
    """A final SDK reply and its private exchange, ready to publish together."""

    item: AssistantMessageItem
    exchange: ModelHistory = field(repr=False)


type _ExecutionEvent = (
    ThreadStreamEvent
    | PersistWorkflow
    | ClientToolRequest
    | ApprovalRequired
    | _SavedWidget
    | _CompletedModelReply
)
ActionUpdate = (
    TextReply
    | ShowWidget
    | ReplaceWidget
    | ProgressUpdateEvent
    | ClientEffectEvent
    | ThreadUpdatedEvent
)
ActionResult = ActionUpdate | ShowForm
type _RunEvent = _ExecutionEvent | ActionResult


@dataclass(frozen=True, slots=True)
class RunAgent:
    """Return from an async widget handler to transfer the turn to the agent.

    Turnspan emits the optional app updates in order before starting the run.
    A form requests its own continuation and cannot precede an agent command.
    """

    text: str = field(repr=False)
    before: tuple[ActionUpdate, ...] = field(default=(), kw_only=True, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("RunAgent requires a non-empty prompt.")
        if not isinstance(self.before, tuple) or not all(
            isinstance(update, ActionUpdate) for update in self.before
        ):
            raise TypeError("RunAgent.before must be a tuple of action updates.")


@dataclass(frozen=True, slots=True)
class UserMessageTurn:
    """A user message saved to a new or existing thread."""

    message: UserMessageItem


@dataclass(frozen=True, slots=True)
class ClientToolTurn:
    """A continuation after a client tool result was saved."""

    tool_call: ClientToolCallItem
    invocation: ClientToolInvocation


@dataclass(frozen=True, slots=True)
class StructuredInputTurn:
    """A continuation after a structured input was answered or skipped."""

    item: StructuredInputItem


@dataclass(frozen=True, slots=True)
class ApprovalTurn:
    """A continuation after an authorized reviewer claimed a paused run."""

    parent_turn_id: str
    checkpoint: ApprovalCheckpoint = field(repr=False)
    decisions: Mapping[str, bool] = field(repr=False)


@dataclass(frozen=True, slots=True)
class RetryTurn:
    """A retry with input already resolved for this caller before admission."""

    message: UserMessageItem
    model_input: list[ResponseInputItemParam] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ActionPromptTurn:
    """An authorized widget action requested model execution."""

    text: str


@dataclass(frozen=True, slots=True)
class WidgetActionTurn:
    """A streaming widget action with its sender, when the client supplied one."""

    action: IncomingAction
    sender: WidgetItem | None
    _revision: str | None = field(default=None, repr=False, compare=False)


type TurnInput = (
    UserMessageTurn
    | ClientToolTurn
    | StructuredInputTurn
    | ApprovalTurn
    | RetryTurn
    | WidgetActionTurn
    | ActionPromptTurn
)


@dataclass(frozen=True, slots=True)
class Turn[TContext]:
    """A durable turn ID, thread snapshot, trigger, and request context.

    Persist thread changes with an explicit patch.
    """

    thread: ThreadMetadata
    input: TurnInput
    context: TContext
    id: str


class TurnOutcome(StrEnum):
    """The result of processing a turn on the server."""

    COMPLETED = "completed"
    WAITING = "waiting"
    CANCELLED = "cancelled"
    FAILED = "failed"
    SUPERSEDED = "superseded"


class TurnState(StrEnum):
    """Durable server milestones for one thread's turn."""

    ACCEPTED = "accepted"
    RUNNING = "running"
    WAITING = "waiting"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    ABANDONED = "abandoned"
    SUPERSEDED = "superseded"


def finish_turn_state(
    state: TurnState, outcome: TurnOutcome, *, is_current: bool
) -> TurnState:
    """Apply a finish outcome to a turn state read inside a store transaction."""
    if not is_current:
        return state
    if state is TurnState.RUNNING:
        return TurnState(outcome.value)
    if state is TurnState.ACCEPTED and outcome is TurnOutcome.CANCELLED:
        return TurnState.ABANDONED
    return state
