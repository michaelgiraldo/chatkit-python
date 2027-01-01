"""Resolve pending tools without running discovery or app hooks."""

from typing import Any

from agents import Agent, FunctionTool, HostedMCPTool
from agents.tool import get_function_tool_origin

from .errors import ApprovalError


def _interruptions(state: dict[str, Any]) -> list[dict[str, Any]]:
    step = state.get("current_step") or {}
    return step.get("data", {}).get("interruptions", [])


def pending_hosted_servers(state: dict[str, Any]) -> set[str]:
    """Match only outstanding requests owned by this run, including on rejection."""
    response = state.get("last_processed_response") or {}
    requests = response.get("mcp_approval_requests", [])
    labels: set[str] = set()
    for item in _interruptions(state):
        raw = item["raw_item"]
        if raw.get("type") != "mcp_approval_request":
            continue
        # A child review is mirrored in the parent. Resolve it recursively
        # against the child's registrations, even if both agents share a label.
        if any(
            item in _interruptions(child)
            for entry in response.get("functions", [])
            if (child := entry.get("agent_run_state")) is not None
        ):
            continue
        label = raw["server_label"]
        matches = [
            entry["mcp_tool"]
            for entry in requests
            if entry["request_item"]["raw_item"] == raw
        ]
        if (
            type(label) is not str
            or not label.strip()
            or item.get("tool_name", raw["name"]) != raw["name"]
            or item["agent"]["name"] != state["current_agent"]["name"]
            or len(matches) != 1
            or matches[0]["name"] != "hosted_mcp"
            or matches[0]["server_label"] != label
        ):
            raise ApprovalError("Cannot verify a pending hosted MCP request.")
        labels.add(label)
    return labels


def hosted_destinations(owner: Agent, labels: set[str]) -> list[tuple[str, str, str]]:
    """Include only stable routing fields in the private checkpoint digest."""
    if type(owner).get_all_tools is not Agent.get_all_tools:
        raise ApprovalError("Hosted MCP approvals require static tool registrations.")
    destinations = []
    for label in sorted(labels):
        matches = [
            tool.tool_config
            for tool in owner.tools
            if isinstance(tool, HostedMCPTool)
            and tool.tool_config["server_label"] == label
        ]
        if len(matches) != 1:
            raise ApprovalError(
                "A pending hosted MCP server is missing or ambiguous. Restore its original registration."
            )
        config = matches[0]
        targets = [
            (key, value)
            for key in ("server_url", "tunnel_id", "connector_id")
            if (value := config.get(key)) is not None
        ]
        if len(targets) != 1:
            raise ApprovalError("A hosted MCP server requires exactly one destination.")
        kind, target = targets[0]
        if type(target) is not str or not target.strip():
            raise ApprovalError("Invalid hosted MCP destination.")
        destinations.append((label, kind, target))
    return destinations


def pending_functions(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Select only this run's pending local functions, excluding completed siblings."""
    pending = _interruptions(state)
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
