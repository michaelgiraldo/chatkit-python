"""A retry must resolve its current input before the store replaces the branch."""

import asyncio
import json
from pathlib import Path

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel, assistant_message
from openai.types.responses import ResponseInputContentParam

from tests._types import RequestContext
from tests.test_native_history import OWNER, message, run
from turnspan.agent_input import InputConverter
from turnspan.attachments import AttachmentFileStore, AttachmentService
from turnspan.errors import InvalidOperationError, UnsupportedOperationError
from turnspan.models import Attachment, FileAttachment, UserMessageItem
from turnspan.operations import (
    AddUserMessage,
    CreateThread,
    DeleteAttachment,
    RetryResponse,
)
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ConflictError, NotFoundError
from turnspan.turns import TurnState


class Files(AttachmentFileStore[RequestContext]):
    async def verify_upload(self, attachment: Attachment, context: RequestContext):
        return attachment.id

    async def delete_attachment(self, attachment_id: str, context: RequestContext):
        pass


class Convert(InputConverter):
    async def attachment_to_message_content(
        self, attachment: Attachment
    ) -> ResponseInputContentParam:
        return {"type": "input_text", "text": "original content"}


def reopen(path, model, converter=Convert, *, uploads=True):
    return Server(
        Agent(name="retry", model=model),
        store=SQLiteThreadStore[RequestContext](path),
        attachments=AttachmentService(files=Files()) if uploads else None,
        input_converter=lambda context: converter(),
        run_config=RunConfig(tracing_disabled=True),
    )


async def seed(path: Path) -> RetryResponse:
    server = reopen(
        path,
        ScriptedModel([
            [assistant_message("read")],
            [assistant_message("later answer")],
        ]),
    )
    await server.register_uploaded_attachment(
        FileAttachment(id="doc", name="example.txt", mime_type="text/plain"), OWNER
    )
    prompt = message("read this")
    prompt.attachments.append("doc")
    start = await server.execute(CreateThread(input=prompt), OWNER)
    assert isinstance(start, StreamingResult) and start.thread_id
    events = await run(start)
    selected = next(
        event.item
        for event in events
        if event.type == "thread.item.done" and isinstance(event.item, UserMessageItem)
    )
    later = await server.execute(
        AddUserMessage(thread_id=start.thread_id, input=message("later question")),
        OWNER,
    )
    assert isinstance(later, StreamingResult)
    await run(later)
    return RetryResponse(thread_id=start.thread_id, item_id=selected.id)


@pytest.mark.parametrize("reason", ["disabled", "missing_converter", "denied"])
async def test_retry_rejection_preserves_history_and_owner(tmp_path: Path, reason: str):
    path = tmp_path / "retry.db"
    retry = await seed(path)

    class Denied(Convert):
        async def attachment_to_message_content(
            self, attachment: Attachment
        ) -> ResponseInputContentParam:
            raise InvalidOperationError("Access revoked.")

    model = ScriptedModel([[assistant_message("still here")]])
    converter = {
        "disabled": Convert,
        "missing_converter": InputConverter,
        "denied": Denied,
    }[reason]
    server = reopen(path, model, converter, uploads=reason != "disabled")
    store = server.store
    t = retry.thread_id
    before = await store.load_thread_items(t, None, 10, "asc", OWNER)
    assert len(before.data) == 4
    await store.begin_turn(t, "existing", OWNER)
    await store.start_turn(t, "existing", OWNER)
    with pytest.raises(
        InvalidOperationError if reason == "denied" else UnsupportedOperationError
    ):
        await server.execute(retry, OWNER)
    assert await store.load_turn_state(t, "existing", OWNER) is TurnState.RUNNING
    assert await store.load_thread_items(t, None, 10, "asc", OWNER) == before
    assert not model.calls
    following = await server.execute(
        AddUserMessage(thread_id=t, input=message("next")), OWNER
    )
    assert isinstance(following, StreamingResult)
    await run(following)
    assert "later answer" in json.dumps(model.calls[0].input)


@pytest.mark.parametrize("race", ["new_turn", "delete_file", "edit", "cancel", "none"])
async def test_retry_converts_once_and_rechecks_before_writing(
    tmp_path: Path, race: str
):
    path = tmp_path / "retry.db"
    retry = await seed(path)
    t = retry.thread_id
    calls = []
    entered, release = asyncio.Event(), asyncio.Event()

    class Delayed(Convert):
        async def attachment_to_message_content(
            self, attachment: Attachment
        ) -> ResponseInputContentParam:
            calls.append(attachment.id)
            entered.set()
            await release.wait()
            return {"type": "input_text", "text": "refreshed content"}

    model = ScriptedModel([[assistant_message("replacement")]])
    server = reopen(path, model, Delayed)
    peer = reopen(path, ScriptedModel([[assistant_message("new answer")]]))
    store = peer.store

    async def snapshot():
        return await store.load_thread_items(t, None, 10, "asc", OWNER)

    before = await snapshot()
    task = asyncio.create_task(server.execute(retry, OWNER))
    try:
        await asyncio.wait_for(entered.wait(), timeout=4)
        assert await snapshot() == before
        if race == "new_turn":
            other = await peer.execute(
                AddUserMessage(thread_id=t, input=message("new question")), OWNER
            )
            assert isinstance(other, StreamingResult)
            await run(other)
        if race == "delete_file":
            await peer.execute(DeleteAttachment(attachment_id="doc"), OWNER)
        if race == "edit":
            item = await store.load_item(t, retry.item_id, OWNER)
            assert isinstance(item, UserMessageItem)
            item.content = message("changed").content
            await store.save_item(t, item, OWNER)
        if race == "cancel":
            task.cancel()
        current = await snapshot()
    finally:
        release.set()
    if race == "none":
        result = await task
        assert isinstance(result, StreamingResult)
        await run(result)
        assert len((await snapshot()).data) == 2
        assert "refreshed content" in json.dumps(model.calls[0].input)
    else:
        error = {"cancel": asyncio.CancelledError, "delete_file": NotFoundError}.get(
            race, ConflictError
        )
        with pytest.raises(error):
            await task
        assert not model.calls
        assert await snapshot() == current
    assert calls == ["doc"]
