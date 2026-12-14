"""Check the starting agent's input policy before granting a tool review."""

import json
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from agents import Agent, FunctionTool, InputGuardrail, RunConfig, RunResultStreaming

from ._responses_policy import _declared_agents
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
        except (
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            RecursionError,
        ) as error:
            if isinstance(error, ApprovalError):
                raise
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
        # RunState reconstructs guardrail objects on resume. The SDK persists
        # their names, not their identities, and orders results by completion.
        passed: Counter[str | None] = Counter()
        for item in state["input_guardrail_results"]:
            if (
                item["guardrail"]["type"] != "input"
                or item["output"]["tripwireTriggered"] is not False
            ):
                raise ApprovalError("The saved input check did not pass.")
            passed[item["guardrail"]["name"]] += 1
        required = Counter(check.name for check in self.checks)
        handoff_checks = self.config and self.config.run_handoff_input_guardrails
        if required - passed or (not handoff_checks and passed != required):
            raise ApprovalError("Cannot verify the saved input checks.")

        policy: list[object] = [
            self.agent.name,
            bool(handoff_checks),
            len(self.agent.input_guardrails),
            [(check.get_name(), check.run_in_parallel) for check in self.checks],
        ]
        response = state.get("last_processed_response") or {}
        for entry in response.get("functions", []):
            nested = entry.get("agent_run_state")
            if nested is not None:
                child = self._child(
                    state["current_agent"]["name"], entry["tool"]["name"]
                )
                policy.append(child._verified_policy(nested))
        return policy

    def _child(self, owner: str, tool_name: str) -> ApprovalInputs:
        # Agents 0.27 exposes neither the child agent nor its RunConfig on
        # the public interruption. Keep that SDK-specific lookup here. Unknown
        # or ambiguous bindings cannot establish which checks were required.
        tools = [
            tool
            for agent in _declared_agents(self.agent)
            if agent.name == owner
            for tool in agent.tools
            if isinstance(tool, FunctionTool) and tool.name == tool_name
        ]
        if len(tools) == 1:
            child = getattr(tools[0], "_agent_instance", None)
            resolve = getattr(tools[0], "_resolve_agent_tool_run_config", None)
            if isinstance(child, Agent) and callable(resolve):
                config = resolve(self.config)
                if config is None or isinstance(config, RunConfig):
                    return ApprovalInputs.capture(child, config)
        raise ApprovalError("Cannot verify the nested agent's input checks.")
