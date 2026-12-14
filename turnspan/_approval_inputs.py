"""Check the starting agent's input policy before granting a tool review."""

from collections import Counter
from dataclasses import dataclass

from agents import Agent, InputGuardrail, RunConfig, RunResultStreaming

from .errors import ApprovalError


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
