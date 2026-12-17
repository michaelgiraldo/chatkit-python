"""Synthetic SDK event stream and ChatKit context setup for adapter tests."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import aclosing
from datetime import datetime
from typing import Literal
from unittest.mock import AsyncMock, Mock

from agents import (
    Agent,
    GuardrailFunctionOutput,
    InputGuardrail,
    InputGuardrailResult,
    InputGuardrailTripwireTriggered,
    OutputGuardrail,
    OutputGuardrailResult,
    OutputGuardrailTripwireTriggered,
    RunConfig,
    Runner,
    RunResultStreaming,
    Session,
    StreamEvent,
)

from turnspan._agent_checkpoints import restore_approval_checkpoint
from turnspan._agent_stream import (
    _DEFAULT_RESPONSE_STREAM_CONVERTER,
    stream_agent_response,
)
from turnspan.agents import AgentContext, ResponseStreamConverter
from turnspan.models import (
    Page,
    Thread,
)
from turnspan.turns import ApprovalCheckpoint, _RunEvent


def make_thread_and_store() -> tuple[Thread, Mock]:
    thread = Thread(id="123", title="Test", created_at=datetime.now(), items=Page())
    store = Mock()
    store.generate_item_id = lambda item_type, thread, context: f"{item_type}_id"
    store.load_thread_items = AsyncMock(return_value=Page())
    store.add_thread_item = AsyncMock()
    return thread, store


class RunResult(RunResultStreaming):
    """Provide the stream methods used by ChatKit with synthetic events."""

    def __init__(self) -> None:
        self.is_complete = False
        self.interruptions = []
        self._test_stage: (
            Literal["model", "input_guardrail", "output_guardrail"] | None
        ) = None
        self._test_events: asyncio.Queue[StreamEvent | Exception | None] = (
            asyncio.Queue()
        )

    @property
    def failure_stage(
        self,
    ) -> Literal["model", "input_guardrail", "output_guardrail"] | None:
        return self._test_stage

    def add_event(self, event: StreamEvent) -> None:
        self._test_events.put_nowait(event)

    def done(self, error: Exception | None = None) -> None:
        self.is_complete = True
        self._test_events.put_nowait(error)

    def cancel(self, mode: Literal["immediate", "after_turn"] = "immediate") -> None:
        self.done()

    async def stream_events(self) -> AsyncIterator[StreamEvent]:
        while (event := await self._test_events.get()) is not None:
            if isinstance(event, Exception):
                if isinstance(event, InputGuardrailTripwireTriggered):
                    self._test_stage = "input_guardrail"
                elif isinstance(event, OutputGuardrailTripwireTriggered):
                    self._test_stage = "output_guardrail"
                raise event
            yield event

    def throw_input_guardrails(self) -> None:
        self.done(
            InputGuardrailTripwireTriggered(
                InputGuardrailResult(
                    guardrail=Mock(spec=InputGuardrail),
                    output=GuardrailFunctionOutput(
                        output_info=None,
                        tripwire_triggered=True,
                    ),
                )
            )
        )

    def throw_output_guardrails(self) -> None:
        self.done(
            OutputGuardrailTripwireTriggered(
                OutputGuardrailResult(
                    guardrail=Mock(spec=OutputGuardrail),
                    output=GuardrailFunctionOutput(
                        output_info=None,
                        tripwire_triggered=True,
                    ),
                    agent=Mock(spec=Agent),
                    agent_output=None,
                )
            )
        )


async def all_events(
    events: AsyncIterator[_RunEvent],
) -> list[_RunEvent]:
    return [event async for event in events]


async def resume_agent_response[TContext](
    context: AgentContext[TContext],
    agent: Agent[AgentContext[TContext]],
    checkpoint: ApprovalCheckpoint,
    decisions: Mapping[str, bool],
    *,
    run_config: RunConfig | None = None,
    session: Session | None = None,
    converter: ResponseStreamConverter = _DEFAULT_RESPONSE_STREAM_CONVERTER,
) -> AsyncGenerator[_RunEvent]:
    """Exercise the SDK checkpoint adapter in isolation from server admission."""
    state = await restore_approval_checkpoint(agent, context, checkpoint, decisions)
    result = Runner.run_streamed(agent, state, run_config=run_config, session=session)
    async with aclosing(
        stream_agent_response(
            context, result, converter=converter, delivery=checkpoint.delivery
        )
    ) as events:
        async for event in events:
            yield event
