"""Check the starting agent's input policy before granting a tool review."""

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from agents import Agent, FunctionTool, InputGuardrail, RunConfig, RunResultStreaming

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

    def binding(self, checkpoint: ApprovalCheckpoint) -> str:
        """Bind the input policy to the same private state and review IDs."""
        try:
            state = json.loads(checkpoint.payload)
            policy = self._verified_policy(state)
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
        digest = sha256(json.dumps(stamp).encode())
        digest.update(checkpoint.payload.encode())
        return digest.hexdigest()

    def verify_checkpoint(self, checkpoint: ApprovalCheckpoint) -> None:
        # Turnspan 16 did not bind the policy. Always verify its saved results
        # against the current checks, even when there is no digest to compare.
        binding = self.binding(checkpoint)
        if checkpoint.input_binding is not None and checkpoint.input_binding != binding:
            raise ApprovalError(
                "The checkpoint does not match its pending reviews or input policy."
            )

    def _verified_policy(self, state: dict[str, Any]) -> list[object]:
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
        if handoff_checks or children:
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

        _verify_results(required, state["input_guardrail_results"])
        for entry in children:
            child = self._child(owner, entry["tool"])
            policy.append(child._verified_policy(entry["agent_run_state"]))
        return policy

    def _child(self, owner: Agent, metadata: dict[str, Any]) -> ApprovalInputs:
        # Bare and namespaced tools can share a name. A saved namespace must
        # still identify exactly one delegate on the worker that resumes it.
        name = metadata["name"]
        namespace = metadata.get("namespace")
        qualified = metadata.get("qualifiedName", name)
        if qualified != (name if namespace is None else f"{namespace}.{name}"):
            raise ApprovalError("The saved tool namespace does not match its name.")
        tools = [
            tool
            for tool in owner.tools
            if isinstance(tool, FunctionTool)
            and tool.name == name
            and tool.qualified_name == qualified
        ]
        if len(tools) == 1:
            # The public interruption exposes neither the child nor its RunConfig.
            child = getattr(tools[0], "_agent_instance", None)
            resolve = getattr(tools[0], "_resolve_agent_tool_run_config", None)
            if isinstance(child, Agent) and callable(resolve):
                config = resolve(self.config)
                if config is None or isinstance(config, RunConfig):
                    return ApprovalInputs.capture(child, config)
        raise ApprovalError("Cannot verify the nested agent's input checks.")


def _handoff_target(source: Agent, name: str) -> Agent:
    # Resolve the standard handoff(agent) wrapper without invoking a routing
    # callback during a read. A dynamic or ambiguous route must be revalidated.
    matches: dict[int, Agent] = {}
    for route in source.handoffs:
        if isinstance(route, Agent):
            target = route
        else:
            ref = getattr(route, "_agent_ref", None)
            target = ref() if callable(ref) else None
        if isinstance(target, Agent) and target.name == name:
            matches[id(target)] = target
    if len(matches) != 1:
        raise ApprovalError("Cannot verify the handoff agent's input checks.")
    return next(iter(matches.values()))


def _check_names(checks: Sequence[InputGuardrail]) -> list[tuple[str, bool]]:
    return [(check.get_name(), check.run_in_parallel) for check in checks]


def _verify_results(
    required: list[InputGuardrail], results: list[dict[str, Any]]
) -> None:
    # Agents 0.27 writes null for an unnamed check and assigns this placeholder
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
    if passed != expected:
        raise ApprovalError("Cannot verify the saved input checks.")
