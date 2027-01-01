"""Save and restore Agents SDK run state for pending tool approvals."""

import json
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Any, Literal
from uuid import uuid4

from agents import (
    Agent,
    RunContextWrapper,
    RunResultStreaming,
    RunState,
    ToolApprovalItem,
)
from agents import __version__ as _AGENTS_SDK_VERSION
from openai.types.responses.response_output_item import McpApprovalRequest
from pydantic import BaseModel

from ._approval_inputs import ApprovalInputs
from ._approval_tools import argument_binding
from ._request import failure_stage
from .diagnostics import Stage
from .errors import ApprovalError, InvalidOperationError
from .turns import ApprovalCheckpoint, ToolReview


def _bind_review_ids(
    approvals: list[ToolApprovalItem], review_ids: tuple[str, ...]
) -> str:
    if (
        not approvals
        or len(approvals) != len(review_ids)
        or len(set(review_ids)) != len(review_ids)
    ):
        raise ApprovalError("The checkpoint does not match its pending reviews.")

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
        raise ApprovalError("Cannot bind a pending tool approval safely.") from None

    if len(set(identities)) != len(identities):
        raise ApprovalError(
            "The SDK returned indistinguishable pending tool approvals."
        )

    # Bind the public IDs to the ordered SDK entries without exposing tool data.
    entries = list(zip(review_ids, identities, strict=True))
    return sha256(json.dumps(entries).encode()).hexdigest()


def _omit_tool_schemas(state: dict[str, Any]) -> None:
    # RunState restores the live tool by lookup key. Its redundant schema
    # can contain defaults that the model did not submit.
    response = state.get("last_processed_response") or {}
    for call in response.get("functions", []):
        call["tool"].pop("paramsJsonSchema", None)
        if (child := call.get("agent_run_state")) is not None:
            _omit_tool_schemas(child)


def create_approval_checkpoint(
    result: RunResultStreaming,
    delivery: Literal["streaming", "reviewed_text"],
    inputs: ApprovalInputs,
) -> ApprovalCheckpoint:
    state = result.to_state()
    approvals = state.get_interruptions()
    review_ids = tuple(f"review_{uuid4().hex}" for _ in approvals)
    # The application restores the live, request-scoped context when resuming.
    saved = state.to_json(context_serializer=lambda _: {})
    _omit_tool_schemas(saved)
    reviews = _bind_review_ids(approvals, review_ids)
    checkpoint = ApprovalCheckpoint(
        sdk_version=_AGENTS_SDK_VERSION,
        payload=json.dumps(saved),
        pending_review_ids=review_ids,
        review_binding=reviews,
        argument_binding=argument_binding(approvals, reviews),
        delivery=delivery,
    )
    return checkpoint.model_copy(update={"input_binding": inputs.binding(checkpoint)})


async def _restore_bound_approvals[TContext](
    agent: Agent[TContext],
    checkpoint: ApprovalCheckpoint,
    *,
    context: TContext | None = None,
    check_arguments: bool = True,
) -> tuple[RunState, dict[str, ToolApprovalItem]]:
    review_ids = checkpoint.pending_review_ids
    state = await RunState.from_string(
        agent,
        checkpoint.payload,
        context_override=RunContextWrapper(context=context),
    )
    approvals = state.get_interruptions()
    if _bind_review_ids(approvals, review_ids) != checkpoint.review_binding:
        raise ApprovalError("The checkpoint does not match its pending reviews.")
    # SDK restore can await live discovery. Check the exact owners and
    # arguments it returned as well as the preflight against static tools.
    if (
        check_arguments
        and argument_binding(approvals, checkpoint.review_binding)
        != checkpoint.argument_binding
    ):
        raise ApprovalError("Cannot verify the effective arguments of a pending tool.")
    return state, dict(zip(review_ids, approvals, strict=True))


def _hosted_label(approval: ToolApprovalItem) -> str | None:
    raw = approval.raw_item
    if isinstance(raw, McpApprovalRequest):
        return raw.server_label
    # SDK 0.30 restores the request as a dictionary.
    if isinstance(raw, dict) and raw.get("type") == "mcp_approval_request":
        return raw["server_label"]
    return None


async def summarize_pending_reviews[TContext](
    agent: Agent[TContext],
    checkpoint: ApprovalCheckpoint,
    summarize: Callable[[ToolReview], str],
) -> dict[str, str]:
    # A read needs no live request context and never runs the agent.
    with failure_stage(Stage.VERIFY_CHECKPOINT):
        _, approvals = await _restore_bound_approvals(agent, checkpoint)
    summaries: dict[str, str] = {}
    with failure_stage(Stage.FORMAT_REVIEW):
        for review_id, approval in approvals.items():
            call = ToolReview(
                agent_name=approval.agent.name,
                tool_name=approval.name,
                tool_namespace=approval.tool_namespace,
                arguments=approval.arguments,
                effective_arguments=approval.effective_arguments,
                mcp_server_label=_hosted_label(approval),
            )
            try:
                summary = summarize(call)
            except Exception:
                # Formatter failures can contain unredacted arguments.
                raise InvalidOperationError(
                    "Could not summarize a pending tool call."
                ) from None
            if type(summary) is not str or not summary.strip():
                raise InvalidOperationError(
                    "Return nonempty text for each pending tool call."
                )
            summaries[review_id] = summary
    return summaries


async def restore_approval_checkpoint[TContext](
    agent: Agent[TContext],
    context: TContext,
    checkpoint: ApprovalCheckpoint,
    decisions: Mapping[str, bool],
    *,
    inputs: ApprovalInputs | None = None,
) -> RunState:
    review_ids = checkpoint.pending_review_ids
    if decisions.keys() != set(review_ids) or any(
        type(decision) is not bool for decision in decisions.values()
    ):
        raise ApprovalError("Provide one boolean decision for each pending review ID.")

    (inputs or ApprovalInputs.capture(agent, None)).verify_checkpoint(
        checkpoint, decisions
    )
    state, approvals = await _restore_bound_approvals(
        agent, checkpoint, context=context, check_arguments=any(decisions.values())
    )
    for review_id, approval in approvals.items():
        if decisions[review_id]:
            state.approve(approval)
        else:
            state.reject(approval)
    return state
