"""Resolve saved local function calls without running discovery or app hooks."""

from typing import Any

from agents import Agent, FunctionTool
from agents.tool import get_function_tool_origin

from .errors import ApprovalError


def pending_functions(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Select only this run's pending local functions, excluding completed siblings."""
    step = state.get("current_step") or {}
    pending = step.get("data", {}).get("interruptions", [])
    functions = (state.get("last_processed_response") or {}).get("functions", [])
    # A child interruption also appears on the parent. Only its own run
    # contains the corresponding direct call. Call IDs can repeat across runs.
    direct = {
        entry["tool_call"]["call_id"]: entry["tool"]
        for entry in functions
        if entry.get("agent_run_state") is None
    }
    calls = []
    for item in pending:
        raw = item["raw_item"]
        origin = item.get("tool_origin") or {}
        if raw.get("type") != "function_call" or origin.get("type") not in (
            "function",
            "agent_as_tool",
        ):
            continue
        tool = direct.get(raw["call_id"])
        if tool is not None and item["agent"]["name"] == state["current_agent"]["name"]:
            if tool["lookupKey"] != item["tool_lookup_key"]:
                raise ApprovalError(
                    "The saved call does not match its tool registration."
                )
            calls.append(item)
    return calls


def _matches(tool: FunctionTool, key: dict[str, Any]) -> bool:
    if tool.is_enabled is False or tool.name != key["name"]:
        return False
    if key["kind"] == "namespaced":
        return tool.qualified_name == f"{key['namespace']}.{tool.name}"
    # Deferred top-level functions and bare functions share a public name.
    kind = "deferred_top_level" if tool.defer_loading else "bare"
    return tool.qualified_name == tool.name and key["kind"] == kind


def resolve_function(owner: Agent, key: dict[str, Any]) -> FunctionTool:
    """Require a single configured route, preserving the SDK's three key kinds."""
    matches = [
        tool
        for tool in owner.tools
        if isinstance(tool, FunctionTool) and _matches(tool, key)
    ]
    if len(matches) != 1:
        raise ApprovalError(
            "A pending tool is missing, disabled or ambiguous. Restore its original registration."
        )
    return matches[0]


def verify_functions(owner: Agent, pending: list[dict[str, Any]]) -> None:
    # Apps can override discovery to supply tools absent from Agent.tools.
    # Only the SDK can evaluate such an inventory with the live run context.
    if type(owner).get_all_tools is not Agent.get_all_tools:
        return
    for item in pending:
        tool = resolve_function(owner, item["tool_lookup_key"])
        origin = get_function_tool_origin(tool)
        if origin is None or origin.to_json_dict() != item["tool_origin"]:
            raise ApprovalError(
                "A pending tool's origin changed. Restore its original registration."
            )
