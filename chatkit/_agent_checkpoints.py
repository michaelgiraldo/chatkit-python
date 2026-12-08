"""Save and restore Agents SDK run state for pending tool approvals."""

from collections.abc import Mapping
from typing import Literal

from agents import (
    Agent,
    RunContextWrapper,
    RunResultStreaming,
    RunState,
    ToolApprovalItem,
)
from agents import __version__ as _AGENTS_SDK_VERSION

from .turns import ApprovalCheckpoint


def _approval_call_ids(approvals: list[ToolApprovalItem]) -> tuple[str, ...]:
    call_ids: list[str] = []
    for approval in approvals:
        call_id = approval.call_id
        if not call_id or call_id in call_ids:
            raise ValueError("Pending tool approvals must have unique call IDs.")
        call_ids.append(call_id)
    return tuple(call_ids)


def create_approval_checkpoint(
    result: RunResultStreaming, delivery: Literal["streaming", "reviewed_text"]
) -> ApprovalCheckpoint:
    # The application restores the live, request-scoped context when resuming.
    return ApprovalCheckpoint(
        sdk_version=_AGENTS_SDK_VERSION,
        payload=result.to_state().to_string(context_serializer=lambda _: {}),
        pending_call_ids=_approval_call_ids(result.interruptions),
        delivery=delivery,
    )


async def restore_approval_checkpoint[TContext](
    agent: Agent[TContext],
    context: TContext,
    checkpoint: ApprovalCheckpoint,
    decisions: Mapping[str, bool],
) -> RunState:
    state = await RunState.from_string(
        agent,
        checkpoint.payload,
        context_override=RunContextWrapper(context=context),
    )
    approvals = state.get_interruptions()
    call_ids = _approval_call_ids(approvals)
    expected_decisions = set(call_ids)
    if not call_ids or expected_decisions != set(checkpoint.pending_call_ids):
        raise ValueError("The checkpoint does not match its pending tool call IDs.")
    if decisions.keys() != expected_decisions or any(
        not isinstance(decision, bool) for decision in decisions.values()
    ):
        raise ValueError("Provide one boolean decision for each pending tool call ID.")

    for approval, call_id in zip(approvals, call_ids, strict=True):
        if decisions[call_id]:
            state.approve(approval)
        else:
            state.reject(approval)
    return state
