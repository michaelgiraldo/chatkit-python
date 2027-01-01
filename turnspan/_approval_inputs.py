"""Check input policy and tool availability for each run in an approval."""

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from agents import (
    Agent,
    InputGuardrail,
    RunConfig,
    RunResultStreaming,
    ToolApprovalItem,
)

from ._approval_tools import (
    argument_binding,
    hosted_destinations,
    pending_functions,
    pending_hosted_servers,
    resolve_function,
    verify_functions,
)
from .errors import ApprovalError
from .turns import ApprovalCheckpoint


@dataclass(frozen=True, slots=True)
class ApprovalInputs:
    """Capture both sources of first-turn checks before the SDK runs."""

    agent: Agent
    config: RunConfig | None
    checks: tuple[InputGuardrail, ...]

    @classmethod
    def capture(cls, agent: Agent, config: RunConfig | None) -> ApprovalInputs:
        extra = config.input_guardrails if config else None
        return cls(agent, config, (*agent.input_guardrails, *(extra or ())))

    def verify_fresh(self, result: RunResultStreaming) -> None:
        # Concurrent checks may finish in either order and may share a name.
        # A handoff can contribute additional checks on the destination agent.
        completed = Counter(
            id(item.guardrail)
            for item in result.input_guardrail_results
            if item.output.tripwire_triggered is False
        )
        if Counter(map(id, self.checks)) - completed:
            raise ApprovalError("Required input checks did not complete successfully.")

    def binding(
        self, checkpoint: ApprovalCheckpoint, *, check_tools: bool = False
    ) -> str:
        """Bind the input policy to the same private state and review IDs."""
        try:
            state = json.loads(checkpoint.payload)
            calls: list[ToolApprovalItem] | None = [] if check_tools else None
            policy = self._verified_policy(state, calls=calls)
            if (
                calls is not None
                and argument_binding(calls, checkpoint.review_binding)
                != checkpoint.argument_binding
            ):
                raise ApprovalError(
                    "Cannot verify the effective arguments of a pending tool."
                )
        except ApprovalError:
            raise
        except AttributeError, KeyError, TypeError, ValueError, RecursionError:
            raise ApprovalError("Cannot verify the saved input checks.") from None
        # A consistency check on trusted storage, not a signature for clients.
        stamp = [
            policy,
            checkpoint.delivery,
            checkpoint.review_binding,
            checkpoint.pending_review_ids,
        ]
        if checkpoint.argument_binding is not None:
            stamp.append(checkpoint.argument_binding)
        digest = sha256(json.dumps(stamp).encode())
        digest.update(checkpoint.payload.encode())
        return digest.hexdigest()

    def verify_checkpoint(
        self,
        checkpoint: ApprovalCheckpoint,
        decisions: Mapping[str, bool] | None = None,
    ) -> None:
        # A complete rejection can finish without the removed local function.
        # Still verify the saved policy, route to each child and review binding.
        reject_all = (
            decisions is not None
            and decisions.keys() == set(checkpoint.pending_review_ids)
            and all(value is False for value in decisions.values())
        )
        binding = self.binding(checkpoint, check_tools=not reject_all)
        if checkpoint.input_binding != binding:
            raise ApprovalError(
                "The checkpoint does not match its pending reviews, tool destinations or input policy."
            )

    def _verified_policy(
        self, state: dict[str, Any], *, calls: list[ToolApprovalItem] | None
    ) -> list[object]:
        """Verify each run separately, including children paused inside an agent tool."""
        if state.get("terminal_unrecoverable"):
            raise ApprovalError("This run cannot be resumed.")
        handoff_checks = bool(self.config and self.config.run_handoff_input_guardrails)
        if state.get("requires_handoff_input_guardrails", False) is not handoff_checks:
            raise ApprovalError("The handoff input policy changed.")

        policy: list[object] = [
            self.agent.name,
            handoff_checks,
            len(self.agent.input_guardrails),
            _check_names(self.checks),
        ]
        required = list(self.checks)
        owner = self.agent
        response = state.get("last_processed_response") or {}
        children = [
            entry
            for entry in response.get("functions", [])
            if entry.get("agent_run_state") is not None
        ]
        pending = pending_functions(state) if calls is not None else []
        # A hosted rejection still has to reach the original server.
        hosted = pending_hosted_servers(state)
        if handoff_checks or children or pending or hosted:
            # Only visited targets contribute results. RunConfig's first-turn
            # checks run once, even if the same agent is visited twice.
            destinations = [
                item["target_agent"]["name"]
                for item in state.get("generated_items", [])
                if item["type"] == "handoff_output_item"
            ]
            # A handoff input filter can remove the transfer from history.
            current = state["current_agent"]["name"]
            if not destinations and current != owner.name:
                destinations.append(current)
            for destination in destinations:
                owner = _handoff_target(owner, destination)
                if handoff_checks:
                    required.extend(owner.input_guardrails)
                    policy.append([owner.name, _check_names(owner.input_guardrails)])
            if owner.name != current:
                raise ApprovalError("Cannot verify the agent that paused this run.")

        # A user correction is an SDK InputItem. Each batch runs the receiving
        # agent's checks and the run checks, even after a handoff.
        optional: list[list[InputGuardrail]] = []
        receiver = self.agent
        adjacent = False
        items = state.get("generated_items", [])
        if any(item["type"] == "input_item" for item in items):
            for item in items:
                if item["type"] == "handoff_output_item":
                    receiver = _handoff_target(receiver, item["target_agent"]["name"])
                if item["type"] != "input_item":
                    adjacent = False
                    continue
                if item["agent"]["name"] != receiver.name:
                    raise ApprovalError(
                        "Cannot verify the agent that received live input."
                    )
                extra = self.config.input_guardrails if self.config else None
                checks = [*receiver.input_guardrails, *(extra or ())]
                policy.append(["input", receiver.name, _check_names(checks)])
                if adjacent:
                    # Several messages can arrive in one batch, or a second
                    # correction can interrupt the first before any output.
                    optional.append(checks)
                else:
                    required.extend(checks)
                adjacent = True
        _verify_results(required, state["input_guardrail_results"], optional)
        if hosted:
            policy.append([
                "hosted_mcp",
                owner.name,
                hosted_destinations(owner, hosted),
            ])
        if pending and calls is not None:
            calls.extend(verify_functions(owner, pending))
        for entry in children:
            child = self._child(owner, entry["tool"])
            policy.append(child._verified_policy(entry["agent_run_state"], calls=calls))
        return policy

    def _child(self, owner: Agent, metadata: dict[str, Any]) -> ApprovalInputs:
        key = metadata["lookupKey"]
        tool = resolve_function(owner, key)
        if (
            metadata.get("namespace") != key.get("namespace")
            or tool.name != metadata["name"]
            or tool.qualified_name != metadata.get("qualifiedName", tool.name)
        ):
            raise ApprovalError("The saved tool namespace does not match its name.")
        # The public interruption exposes neither the child nor its RunConfig.
        child = getattr(tool, "_agent_instance", None)
        resolve = getattr(tool, "_resolve_agent_tool_run_config", None)
        if isinstance(child, Agent) and callable(resolve):
            config = resolve(self.config)
            if config is None or isinstance(config, RunConfig):
                return ApprovalInputs.capture(child, config)
        raise ApprovalError("Cannot verify the nested agent's input checks.")


def _handoff_target(source: Agent, name: str) -> Agent:
    # Follow declared destinations without calling app routing code during
    # a read. An undeclared or ambiguous route must be revalidated.
    matches: dict[int, Agent] = {}
    for route in source.handoffs:
        if isinstance(route, Agent):
            targets = (route,)
        else:
            ref = getattr(route, "_agent_ref", None)
            targets = (*route.target_agents, ref() if callable(ref) else None)
        for target in targets:
            if isinstance(target, Agent) and target.name == name:
                matches[id(target)] = target
    if len(matches) != 1:
        raise ApprovalError("Cannot verify the handoff agent's input checks.")
    return next(iter(matches.values()))


def _check_names(checks: Sequence[InputGuardrail]) -> list[tuple[str, bool]]:
    return [(check.get_name(), check.run_in_parallel) for check in checks]


def _verify_results(
    required: list[InputGuardrail],
    results: list[dict[str, Any]],
    optional: list[list[InputGuardrail]],
) -> None:
    # The SDK writes null for an unnamed check and assigns this placeholder
    # when restoring it. The binding separately records the effective name.
    unnamed = "deserialized_input_guardrail"
    expected = Counter(check.name or unnamed for check in required)
    passed: Counter[str] = Counter()
    if not isinstance(results, list):
        raise ApprovalError("Invalid input check results.")
    for item in results:
        name = item["guardrail"]["name"]
        if (
            item["guardrail"]["type"] != "input"
            or (name is not None and not isinstance(name, str))
            or item["output"]["tripwireTriggered"] is not False
        ):
            raise ApprovalError("The saved input check did not pass.")
        passed[name or unnamed] += 1
    # Optional rounds must also be complete. Never count a partial batch
    # or relax the exact match for a run without corrections.
    if passed == expected:
        return
    remaining = passed - expected
    if expected <= passed:
        for batch in optional:
            names = Counter(check.name or unnamed for check in batch)
            if names <= remaining:
                remaining.subtract(names)
                if not +remaining:
                    return
    raise ApprovalError("Cannot verify the saved input checks.")
