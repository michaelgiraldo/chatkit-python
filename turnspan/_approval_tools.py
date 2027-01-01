"""Resolve pending tools without running discovery or app hooks."""

import json
from hashlib import sha256
from typing import Any

from agents import Agent, FunctionTool, HostedMCPTool, ToolApprovalItem
from agents.tool import get_function_tool_origin

from .errors import ApprovalError


def _interruptions(state: dict[str, Any]) -> list[dict[str, Any]]:
    step = state.get("current_step") or {}
    return step.get("data", {}).get("interruptions", [])


def pending_hosted_servers(state: dict[str, Any]) -> set[str]:
    """Match only outstanding requests owned by this run, including on rejection."""
    response = state.get("last_processed_response") or {}
    requests = response.get("mcp_approval_requests", [])
    # The SDK delays callbacks until every manual interruption is resolved.
    # These requests have no review row but still need their original route.
    invocations = state.get("context", {}).get("tool_invocations", {})
    labels: set[str] = set()
    for request in requests:
        raw = request["request_item"]["raw_item"]
        invocation = invocations.get(raw["id"], {})
        if invocation.get("completed") is True:
            continue
        label = raw["server_label"]
        tool = request["mcp_tool"]
        if (
            raw["type"] != "mcp_approval_request"
            or type(label) is not str
            or not label.strip()
            or tool["name"] != "hosted_mcp"
            or tool["server_label"] != label
        ):
            raise ApprovalError("Cannot verify a pending hosted MCP request.")
        labels.add(label)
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
        if (
            item.get("tool_name", raw["name"]) != raw["name"]
            or item["agent"]["name"] != state["current_agent"]["name"]
            or raw["server_label"] not in labels
            or sum(entry["request_item"]["raw_item"] == raw for entry in requests) != 1
        ):
            raise ApprovalError("Cannot verify a pending hosted MCP request.")
    return labels


def hosted_destinations(
    owner: Agent, labels: set[str]
) -> list[tuple[str, str, str, bool]]:
    """Include only stable routing fields in the private checkpoint digest."""
    if type(owner).get_all_tools is not Agent.get_all_tools:
        raise ApprovalError("Hosted MCP approvals require static tool registrations.")
    destinations = []
    for label in sorted(labels):
        matches = [
            tool
            for tool in owner.tools
            if isinstance(tool, HostedMCPTool)
            and tool.tool_config["server_label"] == label
        ]
        if len(matches) != 1:
            raise ApprovalError(
                "A pending hosted MCP server is missing or ambiguous. Restore its original registration."
            )
        config = matches[0].tool_config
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
        destinations.append((
            label,
            kind,
            target,
            matches[0].on_approval_request is not None,
        ))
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


def verify_functions(
    owner: Agent, pending: list[dict[str, Any]]
) -> list[ToolApprovalItem]:
    # Apps can override discovery to supply tools absent from Agent.tools.
    # Only the SDK can evaluate such an inventory with the live run context.
    if type(owner).get_all_tools is not Agent.get_all_tools:
        return []
    calls = []
    for item in pending:
        tool = resolve_function(owner, item["tool_lookup_key"])
        origin = get_function_tool_origin(tool)
        if origin is None or origin.to_json_dict() != item["tool_origin"]:
            raise ApprovalError(
                "A pending tool's origin changed. Restore its original registration."
            )

        # Let the SDK inspect the same function without invoking discovery.
        # Its constructor infers bare and namespaced keys, but deferred calls
        # can have the same name and namespace.
        calls.append(
            ToolApprovalItem(
                agent=owner,
                raw_item=item["raw_item"],
                tool_name=tool.name,
                tool_namespace=item.get("tool_namespace"),
                tool_origin=origin,
                tool_lookup_key=("deferred_top_level", tool.name)
                if item["tool_lookup_key"]["kind"] == "deferred_top_level"
                else None,
            )
        )
    return calls


def argument_binding(calls: list[ToolApprovalItem], review_binding: str) -> str | None:
    """Bind inspectable arguments to their calls and this checkpoint's review IDs."""
    previews = []
    for call in calls:
        values = call.effective_arguments
        if values is not None:
            previews.append(
                json.dumps(
                    [
                        call.agent.name,
                        call.tool_lookup_key,
                        call.call_id,
                        call.arguments,
                        # Parameter names are unordered. A dictionary passed as
                        # a value exposes its iteration order to the tool.
                        dict(sorted(values.items())),
                    ],
                    allow_nan=False,
                )
            )
    if not previews:
        return None
    # Nested calls can be visited in a different order from the public list.
    return sha256(json.dumps([review_binding, sorted(previews)]).encode()).hexdigest()
