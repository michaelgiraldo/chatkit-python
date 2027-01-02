"""Filtered native handoffs establish a new replay boundary for the active branch."""

import json
from pathlib import Path

import pytest
from agents import Agent, ModelSettings, RunConfig, function_tool, handoff
from agents.testing import ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_native_history import OWNER, allow_text, message, run
from turnspan.models import AssistantMessageItem, UserMessageItem
from turnspan.operations import AddUserMessage, CreateThread, RetryResponse
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


async def test_filtered_handoff_survives_restart_and_retry(tmp_path: Path):
    path = tmp_path / "handoff.sqlite"

    def reopen(root_model: ScriptedModel, child_model: ScriptedModel):
        def sanitize(data):
            return data.clone(
                input_history=({"role": "user", "content": "Sanitized handoff."},),
                new_items=(),
                pre_handoff_items=(),
                input_items=(),
            )

        child = Agent(name="Specialist", model=child_model)
        agent = Agent(
            name="Router",
            model=root_model,
            handoffs=[
                handoff(child, input_filter=sanitize, tool_name_override="delegate")
            ],
        )
        return Server(
            agent,
            store=SQLiteThreadStore[RequestContext](path),
            run_config=RunConfig(tracing_disabled=True),
        )

    initial = reopen(
        ScriptedModel([[assistant_message("Prior private answer.")]]), ScriptedModel([])
    )
    stream = await initial.execute(
        CreateThread(input=message("Prior private question.")), OWNER
    )
    assert isinstance(stream, StreamingResult)
    await run(stream)
    assert stream.thread_id is not None
    thread = stream.thread_id
    specialist = ScriptedModel([[assistant_message("Specialist answer.")]])
    delegated = reopen(
        ScriptedModel([[function_call("delegate", {}, call_id="c")]]), specialist
    )
    delegated_stream = await delegated.execute(
        AddUserMessage(thread_id=thread, input=message("Please delegate.")), OWNER
    )
    assert isinstance(delegated_stream, StreamingResult)
    await run(delegated_stream)
    assert specialist.calls[0].input == [
        {"role": "user", "content": "Sanitized handoff."}
    ]

    final = ScriptedModel([
        [assistant_message("Follow-up answer.")],
        [assistant_message("Replacement answer.")],
    ])
    after_restart = reopen(final, ScriptedModel([]))
    followed = await after_restart.execute(
        AddUserMessage(thread_id=thread, input=message("Follow up.")), OWNER
    )
    assert isinstance(followed, StreamingResult)
    await run(followed)
    continuation = json.dumps(final.calls[0].input)
    assert "Sanitized handoff." in continuation and "Specialist answer." in continuation
    assert (
        "Prior private question." not in continuation
        and "Prior private answer." not in continuation
    )
    thread_items = await after_restart.store.load_thread_items(
        thread, None, 100, "asc", OWNER
    )
    question = next(
        i
        for i in thread_items.data
        if isinstance(i, UserMessageItem)
        and i.content[0].type == "input_text"
        and i.content[0].text == "Please delegate."
    )
    retried = await after_restart.execute(
        RetryResponse(thread_id=thread, item_id=question.id), OWNER
    )
    assert isinstance(retried, StreamingResult)
    await run(retried)
    retry = json.dumps(final.calls[1].input)
    assert "Prior private question." in retry and "Prior private answer." in retry
    assert "Please delegate." in retry and "Specialist answer." not in retry


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize("incompatible", ["guardrail", "store", "extra_body"])
async def test_provider_mode_checks_handoff_target_before_model_call(
    tmp_path: Path, dynamic: bool, incompatible: str, caplog: pytest.LogCaptureFixture
):
    target_model = ScriptedModel([[assistant_message("Should never run.")]])
    target = Agent(
        name="Child",
        model=target_model,
        output_guardrails=[allow_text] if incompatible == "guardrail" else [],
        model_settings=ModelSettings(
            store=False if incompatible == "store" else None,
            extra_body={"store": False} if incompatible == "extra_body" else None,
        ),
    )
    root = Agent(
        name="Parent",
        model=ScriptedModel([
            [function_call("transfer_to_child", {}, call_id="delegate")]
        ]),
        handoffs=[handoff(target) if dynamic else target],
    )

    def build():
        return Server(
            root,
            store=SQLiteThreadStore[RequestContext](tmp_path / "graph.db"),
            memory="responses",
            run_config=RunConfig(tracing_disabled=True),
        )

    if dynamic:
        stream = await build().execute(CreateThread(input=message("Delegate")), OWNER)
        assert isinstance(stream, StreamingResult)
        await run(stream, TurnState.FAILED)
        (record,) = [r for r in caplog.records if r.name == "turnspan"]
        assert vars(record)["turnspan_stage"] == "validate_policy"
        assert vars(record)["turnspan_turn_id"] == stream.turn_id
    else:
        with pytest.raises(ValueError, match="guardrails|storage|ModelSettings"):
            build()
    assert not target_model.calls


@pytest.mark.parametrize(
    "invalid",
    ["memory", "client_tool_continuation", "no_guardrail", "cycle", "disabled"],
)
def test_invalid_reviewed_delivery_fails_at_construction(tmp_path: Path, invalid: str):
    calls = []

    @function_tool
    async def record() -> str:
        """Record a synthetic action."""
        calls.append("tool")
        return "Recorded."

    model = ScriptedModel([
        [function_call("record", {}, call_id="record_1")],
        [assistant_message("Candidate.")],
    ])
    agent = Agent(name="Parent", model=model, tools=[record])
    if invalid == "cycle":
        child = Agent(name="Child", model=model, handoffs=[agent])
        agent.handoffs.append(child)
    if invalid == "disabled":
        agent.handoffs.append(
            handoff(
                Agent(name="Child", model=model, output_guardrails=[allow_text]),
                is_enabled=False,
            )
        )
    reason = (
        "local"
        if invalid in {"memory", "client_tool_continuation"}
        else "output guardrail"
    )
    with pytest.raises(ValueError, match=reason):
        Server(
            agent,
            store=SQLiteThreadStore[RequestContext](tmp_path / "review.db"),
            run_config=RunConfig(tracing_disabled=True),
            delivery="reviewed_text",
            memory="responses" if invalid == "memory" else "local",
            client_tool_continuation="responses"
            if invalid == "client_tool_continuation"
            else "local",
        )
    assert not model.calls and not calls


@pytest.mark.parametrize("review", ["agent", "run_config", "dynamic", "missing"])
async def test_reviewed_delivery_checks_the_final_agent(
    tmp_path: Path, review: str, caplog: pytest.LogCaptureFixture
):
    child = Agent(
        name="Child",
        model=ScriptedModel([[assistant_message("Candidate.")]]),
        output_guardrails=[allow_text] if review in {"agent", "dynamic"} else [],
    )
    parent = Agent(
        name="Parent",
        model=ScriptedModel([
            [function_call("transfer_to_child", {}, call_id="delegate")]
        ]),
        handoffs=[handoff(child) if review in {"dynamic", "missing"} else child],
    )
    server = Server(
        parent,
        store=SQLiteThreadStore[RequestContext](tmp_path / "review.db"),
        run_config=RunConfig(
            tracing_disabled=True,
            output_guardrails=[allow_text] if review == "run_config" else None,
        ),
        delivery="reviewed_text",
    )
    stream = await server.execute(CreateThread(input=message("Delegate")), OWNER)
    assert isinstance(stream, StreamingResult)
    if review == "missing":
        # An opaque handoff can choose its target only at run time.
        events = await run(stream, TurnState.FAILED)
        assert "Candidate." not in str(events)
        (record,) = [r for r in caplog.records if r.name == "turnspan"]
        assert vars(record)["turnspan_stage"] == "validate_policy"
        assert "Candidate." not in caplog.text
    else:
        events = await run(stream)
        assert [
            e.item.content[0].text
            for e in events
            if e.type == "thread.item.done" and isinstance(e.item, AssistantMessageItem)
        ] == ["Candidate."]
