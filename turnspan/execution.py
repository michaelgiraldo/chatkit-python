"""Application-facing execution status. No prompts, decisions or SDK state."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .turns import TurnState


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
class ExecutionStatus:
    """One attempt at a goal. A continuation keeps the goal and advances revision.

    The turn ID is the attempt's unique claim token. Historical waiting rows
    are never actionable. An attempt with no recorded start time can predate
    execution tracking.
    """

    execution_id: str
    revision: int
    turn_id: str
    state: TurnState
    current: bool
    wait: WaitReason | None
    started_at: datetime | None
    local_tool_starts: int

    @property
    def next_step(self) -> NextStep:
        """Never infer permission to repeat an action from a missing reply."""
        if self.state in (TurnState.FAILED, TurnState.CANCELLED, TurnState.SUPERSEDED):
            return NextStep.VERIFY
        if not self.current:
            return NextStep.RELOAD
        if self.state is TurnState.ACCEPTED:
            return NextStep.OPEN
        if self.state is TurnState.RUNNING:
            return NextStep.OBSERVE
        if self.wait is not None:
            return NextStep.ANSWER
        return NextStep.RELOAD
