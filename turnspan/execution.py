"""Application-facing execution status. No prompts, decisions or SDK state."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .turns import TurnState


class EffectOutcome(StrEnum):
    """Evidence about one external write, independent of reply delivery."""

    UNKNOWN = "unknown"
    APPLIED = "applied"
    NOT_APPLIED = "not_applied"


@dataclass(frozen=True, slots=True)
class EffectReceipt:
    """Opaque destination key and the attempt that reserved it."""

    effect_id: str
    turn_id: str
    outcome: EffectOutcome


@dataclass(frozen=True, slots=True, repr=False)
class OperationBinding:
    """Opaque digests of an app key and its exact typed operation.

    Stores must scope the key to the authenticated caller. Keep both values
    private and delete the binding with its originating thread.
    """

    key_digest: str
    payload_digest: str


@dataclass(frozen=True, slots=True)
class OperationReceipt:
    """Read-only snapshot of a previously admitted operation."""

    thread_id: str
    turn_id: str
    state: TurnState


class WaitReason(StrEnum):
    """The input a current wait can accept."""

    APPROVAL = "approval"
    CLIENT_TOOL = "client_tool"
    FORM = "form"


class NextStep(StrEnum):
    """Safe guidance for a caller inspecting a particular attempt."""

    OPEN = "open"
    OBSERVE = "observe"
    ANSWER = "answer"
    VERIFY = "verify"
    RELOAD = "reload"


@dataclass(frozen=True, slots=True)
class ExecutionAttempt:
    """Store-issued identity returned by the exclusive start transaction."""

    execution_id: str
    revision: int
    turn_id: str


@dataclass(frozen=True, slots=True)
class ExecutionStatus(ExecutionAttempt):
    """One attempt at a goal. A continuation keeps the goal and advances revision.

    The turn ID is the attempt's unique claim token. Historical waiting rows
    are never actionable. An attempt with no recorded start time can predate
    execution tracking.
    """

    state: TurnState
    current: bool
    wait: WaitReason | None
    started_at: datetime | None
    local_tool_starts: int
    effects: tuple[EffectReceipt, ...]

    @property
    def next_step(self) -> NextStep:
        """Never infer permission to repeat an action from a missing reply."""
        if self.state in (TurnState.FAILED, TurnState.CANCELLED, TurnState.SUPERSEDED):
            return NextStep.VERIFY
        if self.state is TurnState.RUNNING and self.current:
            return NextStep.OBSERVE
        if any(effect.outcome is EffectOutcome.UNKNOWN for effect in self.effects):
            return NextStep.VERIFY
        if not self.current:
            return NextStep.RELOAD
        if self.state is TurnState.ACCEPTED:
            return NextStep.OPEN
        if self.wait is not None:
            return NextStep.ANSWER
        return NextStep.RELOAD
