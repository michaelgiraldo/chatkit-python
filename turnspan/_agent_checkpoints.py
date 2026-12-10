"""Save and restore Agents SDK run state for pending tool approvals."""

import json
from collections.abc import Mapping
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from agents import (
    Agent,
    RunContextWrapper,
    RunResultStreaming,
    RunState,
    ToolApprovalItem,
)
from agents import __version__ as _AGENTS_SDK_VERSION
from pydantic import BaseModel

from .turns import ApprovalCheckpoint


def _bind_review_ids(
    approvals: list[ToolApprovalItem], review_ids: tuple[str, ...]
) -> str:
    if (
        not approvals
        or len(approvals) != len(review_ids)
        or len(set(review_ids)) != len(review_ids)
    ):
        raise ValueError("The checkpoint does not match its pending reviews.")

    identities: list[str] = []
    try:
        for approval in approvals:
            raw = approval.raw_item
            identities.append(
                json.dumps(
                    [
                        approval.agent.name,
                        approval.name,
                        approval.tool_namespace,
                        approval.tool_origin.to_json_dict()
                        if approval.tool_origin
                        else None,
                        raw.model_dump(mode="json")
                        if isinstance(raw, BaseModel)
                        else raw,
                    ],
                    sort_keys=True,
                    allow_nan=False,
                )
            )
    except TypeError, ValueError:
        raise ValueError("Cannot bind a pending tool approval safely.") from None

    if len(set(identities)) != len(identities):
        raise ValueError("The SDK returned indistinguishable pending tool approvals.")

    # Bind the public IDs to the ordered SDK entries without exposing tool data.
    entries = list(zip(review_ids, identities, strict=True))
    return sha256(json.dumps(entries).encode()).hexdigest()


def create_approval_checkpoint(
    result: RunResultStreaming, delivery: Literal["streaming", "reviewed_text"]
) -> ApprovalCheckpoint:
    state = result.to_state()
    approvals = state.get_interruptions()
    review_ids = tuple(f"review_{uuid4().hex}" for _ in approvals)
    # The application restores the live, request-scoped context when resuming.
    return ApprovalCheckpoint(
        sdk_version=_AGENTS_SDK_VERSION,
        payload=state.to_string(context_serializer=lambda _: {}),
        pending_review_ids=review_ids,
        review_binding=_bind_review_ids(approvals, review_ids),
        delivery=delivery,
    )


async def restore_approval_checkpoint[TContext](
    agent: Agent[TContext],
    context: TContext,
    checkpoint: ApprovalCheckpoint,
    decisions: Mapping[str, bool],
) -> RunState:
    review_ids = checkpoint.pending_review_ids
    if decisions.keys() != set(review_ids) or any(
        type(decision) is not bool for decision in decisions.values()
    ):
        raise ValueError("Provide one boolean decision for each pending review ID.")

    state = await RunState.from_string(
        agent,
        checkpoint.payload,
        context_override=RunContextWrapper(context=context),
    )
    approvals = state.get_interruptions()
    if _bind_review_ids(approvals, review_ids) != checkpoint.review_binding:
        raise ValueError("The checkpoint does not match its pending reviews.")

    for approval, review_id in zip(approvals, review_ids, strict=True):
        if decisions[review_id]:
            state.approve(approval)
        else:
            state.reject(approval)
    return state
