"""Write with the previous release wheel and reopen with the candidate wheel."""

import argparse
import asyncio
import json
import sqlite3
from contextlib import closing, contextmanager
from importlib.metadata import distribution, version
from pathlib import Path
from typing import Literal
from unittest import TestCase
from unittest.mock import Mock

from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunConfig,
    function_tool,
    output_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call
from pydantic import BaseModel, TypeAdapter

from tests._types import RequestContext
from turnspan.errors import ApprovalError, ConflictError
from turnspan.events import ErrorEvent, ThreadItemUpdatedEvent
from turnspan.models import (
    InferenceOptions,
    Thread,
    UserMessageInput,
    UserMessageItem,
    UserMessageTextContent,
)
from turnspan.operations import AddUserMessage, CreateThread, ReadThread, RetryResponse
from turnspan.protocol import encode_message
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState

OWNER = RequestContext(user_id="owner")
REVIEWER = RequestContext(user_id="reviewer")
PRIVATE = "synthetic-tool-result"


class Approval(BaseModel):
    """Keep the IDs seen by the app, independent of the store's representation."""

    thread: str
    turn: str
    review: str
    successor: str | None
    delivery: Literal["streaming", "reviewed_text"]


def message(text: str) -> UserMessageInput:
    return UserMessageInput(
        content=[UserMessageTextContent(text=text)],
        attachments=[],
        inference_options=InferenceOptions(),
    )


@function_tool
async def lookup() -> str:
    return PRIVATE


@output_guardrail
async def allow(_context, _agent, _output: str) -> GuardrailFunctionOutput:
    return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)


def server(
    store: SQLiteThreadStore[RequestContext],
    model: ScriptedModel,
    executions: list[str],
    delivery: Literal["streaming", "reviewed_text"] = "streaming",
) -> Server[RequestContext]:
    @function_tool(needs_approval=True)
    async def publish() -> str:
        executions.append("published")
        return "ok"

    return Server(
        Agent(
            name="Upgrade",
            model=model,
            tools=[lookup, publish],
            output_guardrails=[allow],
        ),
        store=store,
        delivery=delivery,
        run_config=RunConfig(tracing_disabled=True),
    )


async def consume(stream: StreamingResult, expected: TurnState = TurnState.COMPLETED):
    async with stream:
        events = [event async for event in stream]
    assert not any(isinstance(event, ErrorEvent) for event in events)
    assert stream.final_state is expected
    assert all(PRIVATE.encode() not in encode_message(event) for event in events)
    return events


async def write(store: SQLiteThreadStore[RequestContext]) -> list[Approval]:
    executions: list[str] = []
    model = ScriptedModel([
        [function_call("lookup", {}, call_id="lookup")],
        [assistant_message("Saved")],
        [assistant_message("Original reply")],
        [assistant_message("Later reply")],
    ])
    app = server(store, model, executions)
    start = await app.execute(CreateThread(input=message("Remember")), OWNER)
    assert isinstance(start, StreamingResult) and start.thread_id
    await consume(start)
    for text in ("Recall", "Later question"):
        stream = await app.execute(
            AddUserMessage(thread_id=start.thread_id, input=message(text)), OWNER
        )
        assert isinstance(stream, StreamingResult)
        await consume(stream)
    model.assert_complete()

    approvals = []
    for delivery in ("streaming", "reviewed_text"):
        for approved in (False, True):
            model = ScriptedModel([[function_call("publish", {}, call_id="publish")]])
            app = server(store, model, executions, delivery)
            paused = await app.execute(CreateThread(input=message("Publish")), REVIEWER)
            assert (
                isinstance(paused, StreamingResult)
                and paused.thread_id
                and paused.turn_id
            )
            await consume(paused, TurnState.WAITING)
            thread, turn = paused.thread_id, paused.turn_id
            (review,) = await store.load_pending_approval(thread, turn, REVIEWER)
            successor = None
            if approved:
                receipt = await app.approve(thread, turn, {review: True}, REVIEWER)
                assert receipt.state is TurnState.ACCEPTED
                successor = receipt.turn_id
            approvals.append(
                Approval(
                    thread=thread,
                    turn=turn,
                    review=review,
                    successor=successor,
                    delivery=delivery,
                )
            )
    assert executions == []
    return approvals


async def retry(path: Path) -> None:
    store = SQLiteThreadStore[RequestContext](path)
    # This owner must see exactly one thread, even with four other approvals.
    (thread,) = (await store.load_threads(10, None, "asc", OWNER)).data
    items = await store.load_thread_items(thread.id, None, 10, "asc", OWNER)
    _, target, _ = [item for item in items.data if isinstance(item, UserMessageItem)]
    model = ScriptedModel([[assistant_message("Replacement")]])
    app = server(store, model, [])
    stream = await app.execute(
        RetryResponse(thread_id=thread.id, item_id=target.id), OWNER
    )
    assert isinstance(stream, StreamingResult)
    await consume(stream)
    history = json.dumps(model.calls[0].input)
    assert PRIVATE in history and "Recall" in history
    assert "Original reply" not in history and "Later" not in history

    reopened = server(SQLiteThreadStore[RequestContext](path), ScriptedModel([]), [])
    reply = await reopened.execute(ReadThread(thread_id=thread.id), OWNER)
    assert isinstance(reply, Thread)
    transcript = encode_message(reply).decode()
    assert "Replacement" in transcript and "Saved" in transcript
    assert all(text not in transcript for text in (PRIVATE, "Original reply", "Later"))


@contextmanager
def blocked_review():
    """Check the expected diagnostic without printing failures in a passing CI run."""
    case = TestCase()
    with (
        case.assertLogs("turnspan", level="ERROR") as logged,
        case.assertRaises(ApprovalError),
    ):
        yield
    (record,) = logged.records
    assert vars(record)["turnspan_stage"] == "verify_checkpoint"


async def assert_blocked(blocked: Server[RequestContext], item: Approval) -> None:
    """A worker that cannot verify the approval must leave work unclaimed."""
    store = blocked.store
    thread, turn = item.thread, item.turn
    decisions = {item.review: True}
    if item.successor is None:
        summary = Mock(return_value="unexpected")
        with blocked_review():
            await blocked.pending_reviews(thread, turn, REVIEWER, summarize=summary)
        summary.assert_not_called()
        with blocked_review():
            await blocked.approve(thread, turn, decisions, REVIEWER)
        assert await store.load_turn_state(thread, turn, REVIEWER) is TurnState.WAITING
    else:
        receipt = await blocked.approve(thread, turn, decisions, REVIEWER)
        assert receipt.turn_id == item.successor and receipt.state is TurnState.ACCEPTED
        with blocked_review():
            await blocked.continue_approval(thread, item.successor, REVIEWER)
        assert (
            await store.load_turn_state(thread, item.successor, REVIEWER)
            is TurnState.ACCEPTED
        )


async def resume(
    store: SQLiteThreadStore[RequestContext], pending: Approval, writer: str
) -> None:
    executions: list[str] = []
    model = ScriptedModel([[assistant_message("Done")]])
    # Exercise the original checkpoint policy even if the worker default changed.
    app = server(
        store,
        model,
        executions,
        "reviewed_text" if pending.delivery == "streaming" else "streaming",
    )
    if int(writer.split(".")[0]) < 23:
        # The old writer did not bind the effective Python arguments.
        await assert_blocked(app, pending)
        assert not model.calls and not executions
        if pending.successor is None:
            # A known review can still be rejected without invoking the tool.
            stream = await app.resume_approval(
                pending.thread, pending.turn, {pending.review: False}, REVIEWER
            )
            await consume(stream)
            model.assert_complete()
            assert not executions
        return
    await replay_approval(app, pending)
    assert executions == ["published"]
    model.assert_complete()


async def replay_approval(app: Server[RequestContext], pending: Approval) -> None:
    """Preserve the original review IDs, delivery policy and once-only execution."""
    thread, turn = pending.thread, pending.turn
    if pending.successor is None:
        reviews = await app.pending_reviews(
            thread, turn, REVIEWER, summarize=lambda call: call.tool_name or "unknown"
        )
        assert reviews == {pending.review: "publish"}
    decisions = {pending.review: True}
    receipt = await app.approve(thread, turn, decisions, REVIEWER)
    assert receipt.state is TurnState.ACCEPTED
    assert pending.successor is None or receipt.turn_id == pending.successor
    stream = await app.continue_approval(thread, receipt.turn_id, REVIEWER)
    events = await consume(stream)
    assert any(isinstance(e, ThreadItemUpdatedEvent) for e in events) == (
        pending.delivery == "streaming"
    )
    replay = await app.approve(thread, turn, decisions, REVIEWER)
    assert replay.turn_id == receipt.turn_id and replay.state is TurnState.COMPLETED
    with TestCase().assertRaises(ConflictError):
        await app.continue_approval(thread, receipt.turn_id, REVIEWER)


def check_writer_sdks(openai: str, agents: str, agents_url: str | None) -> None:
    client = distribution("openai")
    assert client.version == openai and client.origin is None
    sdk = distribution("openai-agents")
    assert sdk.version == agents
    origin = sdk.origin
    if agents_url is None:
        assert origin is None
    else:
        vcs = getattr(origin, "vcs_info", None)
        assert origin and vcs and vcs.vcs == "git"
        assert f"git+{origin.url}@{vcs.commit_id}" == agents_url


def migration_args(description: str | None) -> argparse.Namespace:
    """Run each writer in its original environment and read with the candidate."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("phase", choices=["write", "read"])
    parser.add_argument("database", type=Path)
    parser.add_argument("writer")
    parser.add_argument("--distribution")
    parser.add_argument("--sdk", nargs=2, metavar=("OPENAI", "AGENTS"))
    parser.add_argument("--agents-url")
    args = parser.parse_args()
    if args.phase == "write":
        assert args.distribution and version(args.distribution) == args.writer
        assert args.sdk
        check_writer_sdks(args.sdk[0], args.sdk[1], args.agents_url)
    return args


async def main() -> None:
    args = migration_args(__doc__)
    path: Path = args.database
    ids = path.with_name(path.name + ".json")
    adapter = TypeAdapter(list[Approval])
    if args.phase == "write":
        if path.exists() or ids.exists():
            raise FileExistsError("Use a new disposable database path.")
        approvals = await write(SQLiteThreadStore[RequestContext](path))
        ids.write_bytes(adapter.dump_json(approvals))
    else:
        if not path.is_file() or not ids.is_file():
            raise FileNotFoundError("Run the write phase first.")
        approvals = adapter.validate_json(ids.read_bytes())
        assert len(approvals) == 4
        assert {(item.delivery, item.successor is not None) for item in approvals} == {
            (delivery, accepted)
            for delivery in ("streaming", "reviewed_text")
            for accepted in (False, True)
        }
        await retry(path)
        store = SQLiteThreadStore[RequestContext](path)
        page = await store.load_threads(10, None, "asc", REVIEWER)
        assert {item.id for item in page.data} == {item.thread for item in approvals}
        for pending in approvals:
            await resume(store, pending, args.writer)

    with closing(sqlite3.connect(path)) as db:
        expected = (
            4 if args.phase == "write" and int(args.writer.split(".")[0]) < 23 else 5
        )
        assert db.execute("PRAGMA user_version").fetchone() == (expected,)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


if __name__ == "__main__":
    asyncio.run(main())
