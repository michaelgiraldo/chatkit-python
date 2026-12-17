"""Detect ambiguous local replay without changing what the SDK receives."""

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from agents import RunConfig, Runner
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from tests._types import RequestContext
from tests.test_callback_history import Mode, reader, resume
from tests.test_native_history import OWNER, message, run
from turnspan._agent_runtime import _count_reused_tool_call_ids
from turnspan.diagnostics import Diagnostic, Outcome, RequestOutcome
from turnspan.observability import TurnspanJSONFormatter
from turnspan.operations import AddUserMessage, CreateThread, RetryResponse
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore


@pytest.mark.parametrize(
    ("memory", "limit"), [("local", None), ("local", 1), ("responses", None)]
)
@pytest.mark.parametrize("callback", ["local", "responses"])
async def test_only_local_replay_reports_reuse_after_callback_restart(
    tmp_path: Path,
    memory: Mode,
    limit: int | None,
    callback: Mode,
    caplog: pytest.LogCaptureFixture,
):
    call_id = "private-provider-id"
    model = ScriptedModel([
        ModelStep(
            output=[function_call("read", {}, call_id=call_id)], response_id="resp_a"
        ),
        ModelStep(output=[assistant_message("First")], response_id="resp_b"),
        ModelStep(
            output=[function_call("read", {}, call_id=call_id)], response_id="resp_c"
        ),
        ModelStep(output=[assistant_message("Second")], response_id="resp_d"),
        ModelStep(output=[assistant_message("Next")], response_id="resp_e"),
        [assistant_message("Retried")],
    ])
    outcomes: list[RequestOutcome] = []
    failures: list[Diagnostic] = []

    def reopen():
        return Server(
            reader(model),
            store=SQLiteThreadStore[RequestContext](tmp_path / "history.db"),
            memory=memory,
            max_exchanges=limit,
            client_tool_continuation=callback,
            run_config=RunConfig(tracing_disabled=True),
            on_request_finished=outcomes.append,
            on_diagnostic=failures.append,
        )

    caplog.set_level(logging.INFO, "turnspan")
    first = await reopen().execute(CreateThread(input=message("Read once")), OWNER)
    assert isinstance(first, StreamingResult) and first.thread_id
    thread = first.thread_id
    await run(await resume(reopen(), thread, first, "private-first"))
    second = await reopen().execute(
        AddUserMessage(thread_id=thread, input=message("Read again")), OWNER
    )
    assert isinstance(second, StreamingResult)
    with patch.object(Runner, "run_streamed", wraps=Runner.run_streamed) as start:
        await run(await resume(reopen(), thread, second, "private-second"))
        # Inspect the SDK boundary before any provider-specific normalization.
        items = start.call_args.kwargs["input"]
        results = [
            (item["call_id"], json.loads(item["output"]))
            for item in items
            if item.get("type") == "function_call_output"
        ]
        expected = [(call_id, "private-first"), (call_id, "private-second")]
        assert results == (expected if callback == "local" else expected[-1:])

    server = reopen()
    follow = await server.execute(
        AddUserMessage(thread_id=thread, input=message("More")), OWNER
    )
    assert isinstance(follow, StreamingResult)
    await run(follow)
    items = await server.store.load_thread_items(thread, None, 100, "asc", OWNER)
    question = next(item for item in items.data if item.type == "user_message")
    retry = await reopen().execute(
        RetryResponse(thread_id=thread, item_id=question.id), OWNER
    )
    assert isinstance(retry, StreamingResult)
    await run(retry)
    model.assert_complete()

    assert not failures
    assert all(
        o.outcome is Outcome.SUCCEEDED and o.failure_id is None for o in outcomes
    )
    assert [o.reused_tool_call_id_count for o in outcomes] == [
        0,
        0,
        0,
        int(callback == "local"),
        int(memory == "local" and limit is None),
        0,
    ]
    records = [r for r in caplog.records if r.name == "turnspan"]
    formatter = TurnspanJSONFormatter()
    assert [json.loads(formatter.format(r)) for r in records] == [
        o.to_dict() for o in outcomes
    ]
    for record, outcome in zip(records, outcomes, strict=True):
        assert record.levelno == logging.INFO
        assert "private-" not in record.getMessage() + formatter.format(record)
        count = outcome.reused_tool_call_id_count
        assert vars(record)["turnspan_reused_tool_call_id_count"] == count
        assert f"reused_tool_call_id_count={count}" in record.getMessage()


@pytest.mark.parametrize(
    ("sequence", "count"),
    [
        ("call:a result:a call:b result:b", 0),
        ("call:a result:a result:a", 0),  # Corrected output only.
        ("result:a call:a result:a", 0),  # Orphan output.
        ("call:a call:a result:a result:a", 0),  # Parallel, no completed pair yet.
        ("call:a result:a other:a", 0),
        ("call:a result:a call:a", 1),
        ("call:a result:a call:a result:a call:a result:a", 1),
        ("call:a call:b result:b result:a call:b call:a", 2),
    ],
)
def test_count_distinct_ids_after_a_completed_pair(sequence: str, count: int):
    kinds = {
        "call": "function_call",
        "result": "function_call_output",
        "other": "message",
    }
    items = [
        {"type": kinds[kind], "call_id": call_id}
        for kind, call_id in (step.split(":") for step in sequence.split())
    ]
    assert _count_reused_tool_call_ids(items) == count


def test_diagnostics_skip_missing_or_malformed_ids_without_invoking_custom_code():
    class CustomItem(dict):
        def get(self, *args, **kwargs):
            raise AssertionError("Unexpected custom lookup")

    items = [
        {"type": kind, "call_id": value}
        for value in (None, "", [], {}, 42)
        for kind in ("function_call", "function_call_output", "function_call")
    ]
    assert _count_reused_tool_call_ids([None, {}, CustomItem(), *items]) == 0
