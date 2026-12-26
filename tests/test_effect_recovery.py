"""Simulate worker loss on both sides of a destination write."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Literal

import pytest
from agents import Agent, RunConfig, RunContextWrapper, function_tool
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_approval_handoffs import pause
from tests.test_native_history import OWNER, allow_text, run
from turnspan.agents import AgentContext
from turnspan.errors import ConflictError, NotFoundError
from turnspan.execution import EffectOutcome, NextStep
from turnspan.server import Server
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


if __name__ == "__main__":
    folder, mode, stop, thread, turn = sys.argv[1:]
    assert mode in ("streaming", "reviewed_text")
    asyncio.run(exit_child(Path(folder), mode, stop, thread, turn))
