"""Simulate worker loss on both sides of a destination write."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from agents import Agent, RunConfig, RunContextWrapper, function_tool
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_approval_handoffs import pause
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.agents import AgentContext
from turnspan.diagnostics import Stage
from turnspan.errors import ConflictError, NotFoundError
from turnspan.execution import EffectOutcome, NextStep
from turnspan.operations import CreateThread
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState


def worker(folder: Path, delivery: Literal["streaming", "reviewed_text"], stop: str):
    @function_tool(needs_approval=True, failure_error_function=None)
    async def mark(ctx: RunContextWrapper[AgentContext[RequestContext]]) -> str:
        async def write(effect_id: str) -> str:
            if stop == "reserved":
                os._exit(78)
            with (folder / "destination").open("a") as sink:
                sink.write(effect_id + "\n")
                sink.flush()
                os.fsync(sink.fileno())
            if stop == "written":
                os._exit(78)
            return "done"

        if stop == "tool":
            os._exit(78)
        value = await ctx.context.run_effect("example-once", write)
        if stop == "recorded":
            os._exit(78)
        return value

    model = ScriptedModel(
        [[function_call("mark", {}, call_id="mark")]]
        if stop == "initial"
        else [[assistant_message("Done")]]
    )
    return Server(
        Agent(name="Example", model=model, tools=[mark]),
        store=SQLiteThreadStore[RequestContext](folder / "recovery.db"),
        run_config=RunConfig(tracing_disabled=True, output_guardrails=[allow_text]),
        delivery=delivery,
    )


async def exit_child(
    folder: Path,
    delivery: Literal["streaming", "reviewed_text"],
    stop: str,
    thread: str,
    turn: str,
):
    stream = await worker(folder, delivery, stop).continue_approval(thread, turn, OWNER)
    if stop == "open":
        os._exit(78)
    async for event in stream:
        if stop == "read" and event.type == "stream_options":
            os._exit(78)
        if (
            stop == "reply"
            and event.type == "thread.item.done"
            and event.item.type == "assistant_message"
        ):
            os._exit(78)
    raise AssertionError(f"Did not reach {stop}")


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize(
    "stop", ["open", "read", "tool", "reserved", "written", "recorded", "reply"]
)
async def test_approval_abrupt_exit(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"], stop: str
):
    server = worker(tmp_path, delivery, "initial")
    thread, parent = await pause(server)
    (review,) = await server.pending_reviews(
        thread, parent, OWNER, summarize=lambda c: "Test"
    )
    votes = {review: True}
    successor = (await server.approve(thread, parent, votes, OWNER)).turn_id
    # Terminate only a disposable subprocess. No real provider or external tool.
    child = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-m",
            "tests.test_effect_recovery",
            str(tmp_path),
            delivery,
            stop,
            thread,
            successor,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert child.returncode == 78, child.stderr
    restarted = worker(tmp_path, delivery, "restart")
    status = await restarted.execution_status(thread, successor, OWNER)
    assert status.execution_id == parent and status.revision == 1
    assert status.local_tool_starts == int(stop not in ("open", "read"))
    target = tmp_path / "destination"
    assert target.exists() == (stop in ("written", "recorded", "reply"))
    if stop in ("reserved", "written", "recorded", "reply"):
        (receipt,) = status.effects
        if target.exists():
            assert target.read_text().splitlines() == [receipt.effect_id]
        expected = (
            EffectOutcome.APPLIED
            if stop in ("recorded", "reply")
            else EffectOutcome.UNKNOWN
        )
        assert receipt.outcome is expected
    else:
        assert not status.effects
    if stop == "open":
        assert status.next_step is NextStep.OPEN
        await run(await restarted.continue_approval(thread, successor, OWNER))
    elif stop == "reply":
        assert status.state is TurnState.COMPLETED
        assert status.next_step is NextStep.RELOAD
    else:
        assert (
            status.state is TurnState.RUNNING and status.next_step is NextStep.OBSERVE
        )
        # We know the worker exited. A timeout alone would not establish this.
        failed = await restarted.interrupt_execution(thread, successor, OWNER)
        assert failed.state is TurnState.FAILED and failed.next_step is NextStep.VERIFY
        if stop in ("reserved", "written"):
            (unknown,) = failed.effects
            result = await restarted.resolve_effect(
                thread, successor, unknown.effect_id, OWNER, applied=target.exists()
            )
            assert result.outcome is (
                EffectOutcome.APPLIED if target.exists() else EffectOutcome.NOT_APPLIED
            )
    duplicate = await restarted.approve(thread, parent, votes, OWNER)
    assert duplicate.turn_id == successor
    assert duplicate.state is (
        TurnState.COMPLETED if stop in ("open", "reply") else TurnState.FAILED
    )
    assert not target.exists() or len(target.read_text().splitlines()) == 1


async def test_effect_scope_and_reservation_race(tmp_path: Path):
    path = tmp_path / "recovery.db"
    store = SQLiteThreadStore[RequestContext](path)
    peer = SQLiteThreadStore[RequestContext](path)
    server = worker(tmp_path, "streaming", "initial")
    thread, parent = await pause(server)
    (review,) = await server.pending_reviews(
        thread, parent, OWNER, summarize=lambda c: "Test"
    )
    turn = (await server.approve(thread, parent, {review: True}, OWNER)).turn_id

    async def reserve(backend, key="operation"):
        return await backend.reserve_effect(thread, turn, key, OWNER)

    with pytest.raises(ConflictError):
        await reserve(peer)
    await store.start_turn(thread, turn, OWNER)
    with pytest.raises(ValueError):
        await reserve(peer, "  ")
    results = await asyncio.gather(
        reserve(store), reserve(peer), return_exceptions=True
    )
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    (receipt,) = (await server.execution_status(thread, turn, OWNER)).effects
    await store.begin_turn(thread, "next", OWNER)
    await store.start_turn(thread, "next", OWNER)
    with pytest.raises(ConflictError):
        await reserve(peer, "late")
    with pytest.raises(ConflictError):
        await store.reserve_effect(thread, "next", "operation", OWNER)
    for other_turn, other_user in [
        ("next", OWNER),
        (turn, RequestContext(user_id="other")),
    ]:
        with pytest.raises(ConflictError):
            await server.resolve_effect(
                thread, other_turn, receipt.effect_id, other_user, applied=True
            )
    for _ in range(2):
        assert (
            await server.resolve_effect(
                thread, turn, receipt.effect_id, OWNER, applied=True
            )
        ).outcome is EffectOutcome.APPLIED
    with pytest.raises(ConflictError):
        await server.resolve_effect(
            thread, turn, receipt.effect_id, OWNER, applied=False
        )
    await store.finish_turn(thread, "next", TurnOutcome.COMPLETED, OWNER)
    await store.delete_thread(thread, OWNER)
    with pytest.raises(NotFoundError):
        await server.execution_status(thread, turn, OWNER)


@pytest.mark.parametrize("stop", [True, False])
@pytest.mark.parametrize(
    ("fault", "stage"),
    [
        ("reserve", Stage.RESERVE_EFFECT),
        ("sdk_reserve_timeout", Stage.RESERVE_EFFECT),
        ("apply", Stage.AGENT_TOOL),
        ("sdk_timeout", Stage.AGENT_TOOL),
        ("app_timeout", Stage.AGENT_TOOL),
        ("resolve", Stage.RESOLVE_EFFECT),
    ],
)
async def test_sdk_default_formatter_cannot_hide_uncertain_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    stage: Stage,
    stop: bool,
):
    store = SQLiteThreadStore[RequestContext](tmp_path / "failure.db")
    reports = []
    write_attempts = []

    async def fail(*args, **kwargs):
        raise OSError("private store detail")

    if fault in ("reserve", "resolve"):
        monkeypatch.setattr(store, fault + "_effect", fail)
    elif fault == "sdk_reserve_timeout":
        reserve = store.reserve_effect

        async def withhold_receipt(*args, **kwargs):
            # A slow worker can commit even if the caller never gets the receipt.
            await reserve(*args, **kwargs)
            await asyncio.Event().wait()

        monkeypatch.setattr(store, "reserve_effect", withhold_receipt)

    sdk_timeout = fault in ("sdk_reserve_timeout", "sdk_timeout")

    @function_tool(timeout=0.1 if sdk_timeout else None)
    async def mark(ctx: RunContextWrapper[AgentContext[RequestContext]]) -> str:
        async def write(effect_id: str):
            write_attempts.append(effect_id)
            if fault == "apply":
                raise TimeoutError("private outcome")
            if fault == "sdk_timeout":
                await asyncio.Event().wait()
            if fault == "app_timeout":
                deadline.reschedule(asyncio.get_running_loop().time())
                await asyncio.sleep(0)
            return "done"

        async with asyncio.timeout(None) as deadline:
            return await ctx.context.run_effect("sample", write)

    model = ScriptedModel([
        [function_call("mark", {}, call_id="test")],
        [assistant_message("misleading")],
    ])
    server = Server(
        Agent(
            name="Example",
            model=model,
            tools=[mark],
            tool_use_behavior="stop_on_first_tool" if stop else "run_llm_again",
        ),
        store=store,
        run_config=RunConfig(tracing_disabled=True),
        on_diagnostic=reports.append,
    )
    result = await server.execute(CreateThread(input=message("Do it")), OWNER)
    assert isinstance(result, StreamingResult) and result.thread_id and result.turn_id
    reservation_args = (result.thread_id, result.turn_id, "sample", OWNER)
    ready_reservation = None
    if fault == "sdk_timeout":
        # The SDK times the entire tool. Start the turn and reserve in SQLite
        # before dispatch so the first suspension inside the tool is the write.
        assert (await anext(result)).type == "thread.created"
        receipt = await store.reserve_effect(*reservation_args)
        ready_reservation = AsyncMock(return_value=receipt)
        monkeypatch.setattr(store, "reserve_effect", ready_reservation)

    async with asyncio.timeout(10):
        events = await run(result, TurnState.FAILED)
    if ready_reservation is not None:
        ready_reservation.assert_awaited_once_with(*reservation_args)
    assert len(model.calls) == 1
    assert [r.stage for r in reports] == [stage]
    assert "private" not in str(events) + str(reports)
    assert "misleading" not in str(events)
    status = await server.execution_status(result.thread_id, result.turn_id, OWNER)
    reopened = SQLiteThreadStore[RequestContext](store.db_path)
    assert (
        await reopened.execution_status(result.thread_id, result.turn_id, OWNER)
        == status
    )
    assert status.state is TurnState.FAILED
    assert status.next_step is NextStep.VERIFY
    if fault == "reserve":
        assert not status.effects and not write_attempts
    else:
        (saved,) = status.effects
        assert saved.outcome is EffectOutcome.UNKNOWN
        assert write_attempts == (
            [] if stage is Stage.RESERVE_EFFECT else [saved.effect_id]
        )


if __name__ == "__main__":
    folder, mode, stop, thread, turn = sys.argv[1:]
    assert mode in ("streaming", "reviewed_text")
    asyncio.run(exit_child(Path(folder), mode, stop, thread, turn))
