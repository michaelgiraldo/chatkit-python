"""Exercise real SDK guardrails against the structured input used by Turnspan."""

import asyncio
import json
from functools import partial
from pathlib import Path
from typing import Literal

import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    InputGuardrail,
    RunConfig,
    input_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_approval_handoffs import pause, record
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan import Server
from turnspan.agents import isolate_input_guardrail
from turnspan.errors import ApprovalError
from turnspan.operations import CreateThread, ReadThread
from turnspan.server import StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


@pytest.mark.parametrize("placement", ["agent", "config"])
@pytest.mark.parametrize("kind", ["callable", "partial"])
async def test_approval_preserves_implicit_guardrail_names(
    tmp_path: Path, placement: str, kind: str
):
    class Check:
        async def __call__(self, ctx, agent, data):
            return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    class Replacement(Check):
        pass

    async def validate(ctx, agent, data, *, enabled):
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=not enabled)

    def worker(*, first=False, changed=False):
        callback = Check() if kind == "callable" else partial(validate, enabled=True)
        checks = [InputGuardrail(Replacement() if changed else callback)]
        model = ScriptedModel(
            [[function_call("record", {}, call_id="one")]]
            if first
            else [[assistant_message("Done")]]
        )
        return Server(
            Agent(
                name="Example",
                tools=[record],
                model=model,
                input_guardrails=checks if placement == "agent" else [],
            ),
            store=SQLiteThreadStore[RequestContext](tmp_path / "guardrail.db"),
            run_config=RunConfig(
                tracing_disabled=True,
                input_guardrails=checks if placement == "config" else [],
            ),
        )

    first = worker(first=True)
    thread, turn = await pause(first)
    assert isinstance(first.store, SQLiteThreadStore)
    checkpoint = await first.store.load_pending_checkpoint(thread, turn, OWNER)
    (result,) = json.loads(checkpoint.payload)["input_guardrail_results"]
    assert result["guardrail"]["name"] is None
    with pytest.raises(ApprovalError):
        await worker(changed=True).pending_reviews(
            thread, turn, OWNER, summarize=lambda _: "Record"
        )
    restored = worker()
    (review,) = await restored.pending_reviews(
        thread, turn, OWNER, summarize=lambda _: "Record"
    )
    await run(await restored.resume_approval(thread, turn, {review: True}, OWNER))


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("placement", ["agent", "config", "both", "handoff"])
async def test_structured_input_isolated_across_checks(
    tmp_path: Path,
    delivery: Literal["streaming", "reviewed_text"],
    parallel: bool,
    placement: str,
):
    mutated = asyncio.Event()
    observed = []
    ok = GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @input_guardrail(run_in_parallel=parallel)
    async def redact(ctx, agent, data):
        data[0]["content"][0]["text"] = "guardrail-only"
        data.append({"role": "user", "content": "guardrail-only"})
        mutated.set()
        return ok

    @input_guardrail(run_in_parallel=parallel)
    async def inspect(ctx, agent, data):
        await asyncio.wait_for(mutated.wait(), 2)
        observed.append((data[0]["content"][0]["text"], "guardrail-only" in str(data)))
        return ok

    checks = [redact, inspect]
    original = [c.guardrail_function for c in checks]
    model = ScriptedModel([[assistant_message("Done")]])
    target = Agent(
        name="Worker",
        model=model,
        output_guardrails=[allow_text],
        input_guardrails=checks
        if placement in ("agent", "handoff")
        else [redact]
        if placement == "both"
        else [],
    )
    root = target
    if placement == "handoff":
        root = Agent(
            name="Router",
            handoffs=[target],
            model=ScriptedModel([
                [function_call("transfer_to_worker", {}, call_id="route")]
            ]),
        )
    config = RunConfig(
        tracing_disabled=True,
        run_handoff_input_guardrails=placement == "handoff",
        input_guardrails=checks
        if placement == "config"
        else [inspect]
        if placement == "both"
        else [],
    )
    server = Server(
        root,
        store=SQLiteThreadStore[RequestContext](tmp_path / "guards.db"),
        run_config=config,
        delivery=delivery,
    )
    stream = await server.execute(CreateThread(input=message("original")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id
    await run(stream)
    assert observed == [("original", False)]
    assert "guardrail-only" not in str(model.calls[-1].input)
    assert "guardrail-only" not in str(
        await server.execute(ReadThread(thread_id=stream.thread_id), OWNER)
    )
    assert [c.guardrail_function for c in checks] == original


async def test_guardrail_mutation_cannot_conceal_a_blocked_item(tmp_path: Path):
    changed = asyncio.Event()

    @input_guardrail(run_in_parallel=False)
    async def clear(ctx, agent, data):
        data.clear()
        changed.set()
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @input_guardrail(run_in_parallel=False)
    async def block(ctx, agent, data):
        await asyncio.wait_for(changed.wait(), 2)
        return GuardrailFunctionOutput(
            output_info=None, tripwire_triggered="forbidden" in str(data)
        )

    model = ScriptedModel([[assistant_message("Unreachable")]])
    server = Server(
        Agent(name="Worker", model=model, input_guardrails=[clear, block]),
        store=SQLiteThreadStore[RequestContext](tmp_path / "blocked.db"),
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("forbidden")), OWNER)
    assert isinstance(stream, StreamingResult)
    await run(stream, TurnState.FAILED)
    assert not model.calls


async def test_nested_tool_checks_receive_private_structured_input(tmp_path: Path):
    changed = asyncio.Event()
    seen = []
    ok = GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @input_guardrail(run_in_parallel=False)
    async def clear(ctx, agent, data):
        data[0]["content"] = "changed"
        changed.set()
        return ok

    @input_guardrail(run_in_parallel=False)
    async def observe(ctx, agent, data):
        await asyncio.wait_for(changed.wait(), 2)
        seen.append(data[0]["content"])
        return ok

    child = ScriptedModel([[assistant_message("answer")]])
    nested = Agent(
        name="Nested",
        model=child,
        input_guardrails=[isolate_input_guardrail(check) for check in (clear, observe)],
    )
    worker = Agent(
        name="Worker",
        tools=[
            nested.as_tool(
                "task",
                "Delegate",
                input_builder=lambda *args, **kwargs: [
                    {"role": "user", "content": "original"}
                ],
            )
        ],
        model=ScriptedModel([
            [function_call("task", {"input": "test"}, call_id="one")],
            [assistant_message("done")],
        ]),
    )
    server = Server(
        worker,
        store=SQLiteThreadStore[RequestContext](tmp_path / "nested.db"),
        run_config=RunConfig(tracing_disabled=True),
    )
    stream = await server.execute(CreateThread(input=message("hello")), OWNER)
    assert isinstance(stream, StreamingResult)
    await run(stream)
    assert seen == ["original"]
    assert "changed" not in str(child.calls[0].input)
