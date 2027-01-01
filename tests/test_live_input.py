"""Exercise native SDK live steering through independent workers on one database."""

import asyncio
import json
from pathlib import Path
from typing import Literal

import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunConfig,
    function_tool,
    input_guardrail,
    output_guardrail,
)
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from openai.types.responses import ResponseInputItemParam

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.agent_input import InputConverter
from turnspan.errors import (
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    UnsupportedOperationError,
)
from turnspan.fastapi import ChatKitStreamingResponse, process_operation
from turnspan.models import UserMessageItem
from turnspan.operations import AddUserMessage, CreateThread
from turnspan.protocol import parse_request
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


class PausedModel(ScriptedModel):
    def __init__(self, mode: Literal["steer", "queue", "defer"] = "steer"):
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.mode: Literal["steer", "queue", "defer"] = mode

        async def delayed(_call):
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            return [assistant_message("Original answer")]

        super().__init__([ModelStep.respond(delayed)])

    def get_live_input_mode(self) -> Literal["steer", "queue", "defer"]:
        return self.mode


def app(
    path: Path,
    model: ScriptedModel | None = None,
    *,
    delivery: Literal["streaming", "reviewed_text"] = "streaming",
    checks=(),
    tools=(),
    outputs=(allow_text,),
    enabled=True,
    **kwargs,
) -> Server[RequestContext]:
    return Server(
        Agent(
            name="Guide",
            model=model or ScriptedModel([]),
            input_guardrails=list(checks),
            tools=list(tools),
            output_guardrails=list(outputs),
        ),
        store=SQLiteThreadStore[RequestContext](path),
        run_config=RunConfig(tracing_disabled=True),
        delivery=delivery,
        live_input=enabled,
        **kwargs,
    )


async def start(server: Server[RequestContext]):
    stream = await server.execute(CreateThread(input=message("Original prompt")), OWNER)
    assert isinstance(stream, StreamingResult) and stream.thread_id and stream.turn_id
    return stream, stream.thread_id, stream.turn_id


async def snapshot(path, thread, turn):
    store = SQLiteThreadStore[RequestContext](path)
    return await store.live_input_queue(
        thread, turn, OWNER, producer=False
    ).inspect_recovery()


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("mode", ["steer", "queue"])
async def test_redirect_and_reopen(tmp_path, delivery, mode):
    path = tmp_path / "turns.db"
    model = PausedModel(mode)
    model.enqueue([assistant_message("Corrected answer")])
    stream, thread, turn = await start(app(path, model, delivery=delivery))
    producer = app(path)
    async with asyncio.timeout(10):
        task = asyncio.create_task(run(stream))
        await model.started.wait()
        assert (
            await producer.steer(thread, turn, "Change course", OWNER, message_id="m")
            == "m"
        )
        if mode == "queue":
            model.release.set()
        events = await task
    assert model.cancelled.is_set() == (mode == "steer")
    assert "Original answer" not in str(events) or (
        mode == "queue" and delivery == "streaming"
    )
    assert "Corrected answer" in str(events)
    assert len(model.calls) == 2
    assert str(model.calls[1].input).count("Change course") == 1
    state = await snapshot(path, thread, turn)
    assert not state.active and not state.pending and not state.applying
    with pytest.raises(ConflictError):
        await producer.steer(thread, turn, "Too late", OWNER, message_id="later")
    replay = ScriptedModel([[assistant_message("Recalled")]])
    following = await app(path, replay).execute(
        AddUserMessage(thread_id=thread, input=message("Continue")), OWNER
    )
    assert isinstance(following, StreamingResult)
    await run(following)
    assert str(replay.calls[0].input).count("Change course") == 1
    assert "Too late" not in str(replay.calls[0].input)


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
@pytest.mark.parametrize("schedule", ["single", "batch", "interrupt_twice"])
async def test_correction_before_approval(tmp_path, delivery, schedule):
    path = tmp_path / "turns.db"
    model = PausedModel("queue" if schedule == "batch" else "steer")
    checks, executed = [], []
    second_request = asyncio.Event()
    if schedule == "interrupt_twice":

        async def delayed(call):
            second_request.set()
            await asyncio.Event().wait()
            return [assistant_message("Unexpected")]

        model.enqueue(ModelStep.respond(delayed))

    @input_guardrail(run_in_parallel=False)
    async def check(ctx, agent, data):
        checks.append(str(data))
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @function_tool(needs_approval=True)
    async def save(name: str = "Revised") -> str:
        executed.append(name)
        return "Done"

    model.enqueue([function_call("save", {}, call_id="one")])

    def reopen(current: ScriptedModel):
        return app(path, current, checks=[check], tools=[save], delivery=delivery)

    stream, thread, turn = await start(reopen(model))
    async with asyncio.timeout(10):
        task = asyncio.create_task(run(stream, TurnState.WAITING))
        await model.started.wait()
        producer = app(path)
        await producer.steer(thread, turn, "Update it", OWNER, message_id="revise")
        if schedule == "interrupt_twice":
            await second_request.wait()
        if schedule != "single":
            await producer.steer(thread, turn, "Another edit", OWNER, message_id="more")
        if schedule == "batch":
            model.release.set()
        await task
    assert not executed
    assert len(checks) == (3 if schedule == "interrupt_twice" else 2)
    assert "Update it" in checks[1]
    if schedule != "single":
        assert "Another edit" in checks[-1]
    assert not (await snapshot(path, thread, turn)).active
    next_model = ScriptedModel([[assistant_message("Saved")]])
    resumed = reopen(next_model)
    (review,) = await resumed.pending_reviews(
        thread, turn, OWNER, summarize=lambda call: call.agent_name
    )
    await run(await resumed.resume_approval(thread, turn, {review: True}, OWNER))
    assert executed == ["Revised"]
    assert str(next_model.calls[0].input).count("Update it") == 1
    if schedule != "single":
        assert str(next_model.calls[0].input).count("Another edit") == 1


async def test_deferred_input_is_scoped_and_deduplicated(tmp_path: Path):
    path = tmp_path / "pending.db"
    model = PausedModel("defer")
    stream, thread, turn = await start(app(path, model))
    prepared = []

    async def prepare(thread, item, context):
        prepared.append(item.content[0].text)
        if prepared[-1] == "deny":
            raise InvalidOperationError("Rejected")
        item.content[0].text = "prepared " + prepared[-1]
        return item

    class Convert(InputConverter):
        async def convert(self, item) -> list[ResponseInputItemParam]:
            assert isinstance(item, UserMessageItem)
            return [{"role": "user", "content": "converted " + item.content[0].text}]

    producer = app(
        path, prepare_user_message=prepare, input_converter=lambda ctx: Convert()
    )

    async def send(text, user=OWNER):
        return await producer.steer(thread, turn, text, user, message_id="one")

    with pytest.raises(ConflictError):
        await send("early")
    async with asyncio.timeout(10):
        task = asyncio.create_task(run(stream))
        await model.started.wait()
        with pytest.raises(NotFoundError):
            await send("denied", RequestContext(user_id="different"))
        with pytest.raises(UnsupportedOperationError):
            await app(path, enabled=False).steer(
                thread, turn, "disabled", OWNER, message_id="id"
            )
        assert not prepared
        with pytest.raises(InvalidOperationError):
            await send("deny")
        assert await send("first") == await send("first") == "one"
        with pytest.raises(ConflictError):
            await send("changed")
        model.release.set()
        await task
    state = await snapshot(path, thread, turn)
    assert not state.active and not state.applying
    assert [(item.id, item.text) for item in state.pending] == [
        ("one", "converted prepared first")
    ]
    later = ScriptedModel([[assistant_message("Next response")]])
    follow = await app(path, later).execute(
        AddUserMessage(thread_id=thread, input=message("Next")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    assert "converted prepared first" not in str(later.calls[0].input)
    assert (await snapshot(path, thread, turn)).pending == state.pending


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (" ", "id"),
        ("text", ""),
        ("\udfff", "key"),
        ("ok", "ü" * 65),
        ("🍎" * 16385, "key"),
    ],
)
async def test_invalid_arguments_never_reach_storage(tmp_path, text, key):
    with pytest.raises(InvalidOperationError):
        await app(tmp_path / "invalid.db").steer(
            "unknown", "unknown", text, OWNER, message_id=key
        )


@pytest.mark.parametrize(
    "case", ["multiple", "system", "media", "metadata", "oversized"]
)
async def test_never_drop_context_from_a_custom_converter(tmp_path, case):
    path = tmp_path / "policies.db"
    model = PausedModel("defer")
    stream, thread, turn = await start(app(path, model))

    class Custom(InputConverter):
        async def convert(self, item):
            user = {"role": "user", "content": "change"}
            return {
                "multiple": [user, user],
                "system": [dict(user, role="system")],
                "media": [dict(user, content=[{"type": "input_image"}])],
                "metadata": [dict(user, id="other")],
                "oversized": [dict(user, content="x" * 65537)],
            }[case]

    async with asyncio.timeout(10):
        task = asyncio.create_task(run(stream))
        await model.started.wait()
        with pytest.raises(InvalidOperationError):
            await app(path, input_converter=lambda ctx: Custom()).steer(
                thread, turn, "change", OWNER, message_id="one"
            )
        model.release.set()
        await task
    assert not (await snapshot(path, thread, turn)).pending


async def test_finish_during_preparation_cannot_retarget_input(tmp_path):
    path = tmp_path / "race.db"
    model = PausedModel("defer")
    stream, thread, turn = await start(app(path, model))
    task = asyncio.create_task(run(stream))

    async def prepare(thread, item, ctx):
        model.release.set()
        await task
        return item

    async with asyncio.timeout(10):
        await model.started.wait()
        with pytest.raises(ConflictError):
            await app(path, prepare_user_message=prepare).steer(
                thread, turn, "late", OWNER, message_id="one"
            )
    assert not (await snapshot(path, thread, turn)).pending


@pytest.mark.parametrize("blocked", ["input", "output"])
async def test_failing_correction_never_publishes_reviewed_text(
    tmp_path, blocked, caplog
):
    path = tmp_path / "reviewed.db"
    model = PausedModel("queue")
    model.enqueue([assistant_message("Blocked answer")])

    @input_guardrail
    async def inbound(ctx, agent, data):
        return GuardrailFunctionOutput(
            output_info=None,
            tripwire_triggered=blocked == "input" and "sensitive" in str(data),
        )

    @output_guardrail
    async def review(ctx, agent, output):
        return GuardrailFunctionOutput(
            output_info=None,
            tripwire_triggered=blocked == "output" and output == "Blocked answer",
        )

    server = app(
        path,
        model,
        checks=[inbound],
        outputs=[allow_text, review],
        delivery="reviewed_text",
    )
    stream, thread, turn = await start(server)
    async with asyncio.timeout(10):
        task = asyncio.create_task(run(stream, TurnState.FAILED))
        await model.started.wait()
        await server.steer(thread, turn, "sensitive", OWNER, message_id="one")
        model.release.set()
        events = await task
    assert len(model.calls) == (1 if blocked == "input" else 2)
    assert not (await snapshot(path, thread, turn)).active
    for value in ("sensitive", "Original answer", "Blocked answer"):
        assert value not in str(events)
        assert value not in caplog.text


@pytest.mark.parametrize("enabled", [True, False])
async def test_fastapi_stream_identifies_only_opted_in_turns(
    tmp_path: Path, enabled: bool
):
    path = tmp_path / "http.db"
    model = PausedModel()
    model.enqueue([assistant_message("Updated")])
    server = app(path, model, enabled=enabled)
    body = {
        "type": "threads.create",
        "params": {"input": message("Original").model_dump()},
    }
    response = await process_operation(server, parse_request(json.dumps(body)), OWNER)
    assert isinstance(response, ChatKitStreamingResponse)

    async def consume():
        return [chunk async for chunk in response.body_iterator]

    async with asyncio.timeout(10):
        task = asyncio.create_task(consume())
        await model.started.wait()
        thread = response.headers.get("X-Turnspan-Thread-ID")
        turn = response.headers.get("X-Turnspan-Turn-ID")
        if enabled:
            assert thread and turn
            await app(path).steer(
                thread, turn, "New direction", OWNER, message_id="one"
            )
        else:
            assert not thread and not turn
            model.release.set()
        chunks = await task
    assert ("Updated" if enabled else "Original answer") in str(chunks)


async def test_cancelled_reader_releases_the_queue(tmp_path):
    path = tmp_path / "cancel.db"
    model = PausedModel("defer")
    stream, thread, turn = await start(app(path, model))
    async with asyncio.timeout(10):
        task = asyncio.create_task(run(stream))
        await model.started.wait()
        await app(path).steer(thread, turn, "unread", OWNER, message_id="one")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await stream.aclose()
    state = await snapshot(path, thread, turn)
    assert not state.active and not state.applying
    assert [item.text for item in state.pending] == ["unread"]
    assert model.cancelled.is_set()


@pytest.mark.parametrize(
    ("handoff_checks", "mode", "fault"),
    [
        (False, "steer", None),
        (True, "steer", None),
        (False, "queue", None),
        (True, "queue", None),
        (True, "steer", "missing"),
        (True, "steer", "blocked"),
    ],
)
async def test_correct_first_handoff_request_before_approval(
    tmp_path, handoff_checks, mode, fault, monkeypatch
):
    path = tmp_path / "handoff.db"
    model = PausedModel(mode)
    model.enqueue([function_call("save", {}, call_id="tool")])
    checks = []
    executed = []

    @input_guardrail(name="configured", run_in_parallel=False)
    async def configured(ctx, agent, data):
        checks.append(("run", agent.name))
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @input_guardrail(name="specialist", run_in_parallel=False)
    async def targeted(ctx, agent, data):
        checks.append(("agent", agent.name))
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    @function_tool(needs_approval=True)
    async def save() -> str:
        executed.append("saved")
        return "OK"

    def worker(current):
        specialist = Agent(
            name="Specialist", model=current, tools=[save], input_guardrails=[targeted]
        )
        return Server(
            Agent(
                name="Router",
                model=ScriptedModel([
                    [function_call("transfer_to_specialist", {}, call_id="x")]
                ]),
                handoffs=[specialist],
            ),
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(
                tracing_disabled=True,
                run_handoff_input_guardrails=handoff_checks,
                input_guardrails=[configured],
            ),
            live_input=True,
        )

    if fault:
        from turnspan import _agent_stream

        create = _agent_stream.create_approval_checkpoint

        def incomplete(result, delivery, inputs):
            # Damage only the run check on the correction, leaving the first
            # and repeated destination checks in place.
            results = result.input_guardrail_results
            index = max(
                i
                for i, item in enumerate(results)
                if item.guardrail.name == "configured"
            )
            if fault == "missing":
                del results[index]
            else:
                results[index].output.tripwire_triggered = True
            return create(result, delivery, inputs)

        monkeypatch.setattr(_agent_stream, "create_approval_checkpoint", incomplete)

    server = worker(model)
    stream, thread, turn = await start(server)
    async with asyncio.timeout(10):
        outcome = TurnState.FAILED if fault else TurnState.WAITING
        task = asyncio.create_task(run(stream, outcome))
        await model.started.wait()
        await server.steer(thread, turn, "Change", OWNER, message_id="one")
        if mode == "queue":
            model.release.set()
        await task
    assert checks.count(("run", "Router")) == checks.count(("run", "Specialist")) == 1
    expected = 1 if not handoff_checks else (3 if mode == "steer" else 2)
    assert checks.count(("agent", "Specialist")) == expected
    assert executed == []
    restored = worker(ScriptedModel([[assistant_message("OK")]]))
    if fault:
        with pytest.raises(ConflictError):
            await restored.pending_reviews(
                thread, turn, OWNER, summarize=lambda call: call.agent_name
            )
        return
    decisions = await restored.pending_reviews(
        thread, turn, OWNER, summarize=lambda call: call.agent_name
    )
    (review,) = decisions
    assert decisions[review] == "Specialist"
    await run(await restored.resume_approval(thread, turn, {review: True}, OWNER))
    assert executed == ["saved"]
