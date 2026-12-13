"""A retry must resolve its current input before the store replaces the branch."""

import asyncio
import json
from pathlib import Path

import httpx2
import pytest
from agents import Agent, OpenAIResponsesModel, RunConfig
from agents.testing import ScriptedModel, assistant_message
from openai.types.responses import ResponseUserInputContentParam

from tests._types import RequestContext
from tests.helpers.provider import mock_client, responses_stream
from tests.test_native_history import OWNER, message, run
from turnspan.agent_input import InputConverter
from turnspan.attachments import AttachmentFileStore, AttachmentService
from turnspan.errors import (
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    UnsupportedOperationError,
)
from turnspan.models import Attachment, FileAttachment, UserMessageItem
from turnspan.operations import (
    AddUserMessage,
    CreateThread,
    DeleteAttachment,
    RetryResponse,
)
from turnspan.protocol import encode_message
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnState


class Files(AttachmentFileStore[RequestContext]):
    async def verify_upload(self, attachment: Attachment, context: RequestContext):
        return attachment.id

    async def delete_attachment(self, attachment_id: str, context: RequestContext):
        pass


class Convert(InputConverter):
    async def attachment_to_message_content(
        self, attachment: Attachment
    ) -> ResponseUserInputContentParam:
        return {"type": "input_text", "text": "original content"}


def reopen(path, model, converter: type[InputConverter] = Convert, *, uploads=True):
    return Server(
        Agent(name="retry", model=model),
        store=SQLiteThreadStore[RequestContext](path),
        attachments=AttachmentService(files=Files()) if uploads else None,
        input_converter=lambda context: converter(),
        run_config=RunConfig(tracing_disabled=True),
    )


@pytest.mark.parametrize("source", ["file_id", "audio_url"])
async def test_astra_audio_replay_and_retry(tmp_path: Path, source: str):
    path = tmp_path / "audio.db"
    requests: list[dict] = []
    lookups: list[str] = []

    class AudioConverter(InputConverter):
        async def attachment_to_message_content(
            self, attachment: Attachment
        ) -> ResponseUserInputContentParam:
            lookups.append(attachment.id)
            if source == "file_id":
                return {
                    "type": "input_audio",
                    "file_id": f"file-private-{len(lookups)}",
                }
            return {"type": "input_audio", "audio_url": "data:audio/mpeg;base64,SUQz"}

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/responses"
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=responses_stream(
                len(requests), model="gpt-6.3-astra", phase="final_answer"
            ),
        )

    async with mock_client(respond) as provider:
        model = OpenAIResponsesModel("gpt-6.3-astra", provider)
        app = reopen(path, model, AudioConverter)
        await app.register_uploaded_attachment(
            FileAttachment(id="clip", name="clip.mp3", mime_type="audio/mpeg"), OWNER
        )
        prompt = message("Describe the sound.")
        prompt.attachments.append("clip")
        first = await app.execute(CreateThread(input=prompt), OWNER)
        assert isinstance(first, StreamingResult) and first.thread_id
        events = await run(first)
        selected = next(
            e.item
            for e in events
            if e.type == "thread.item.done" and isinstance(e.item, UserMessageItem)
        )
        for operation in (
            AddUserMessage(thread_id=first.thread_id, input=message("Follow up")),
            RetryResponse(thread_id=first.thread_id, item_id=selected.id),
        ):
            stream = await reopen(path, model, AudioConverter).execute(operation, OWNER)
            assert isinstance(stream, StreamingResult)
            events.extend(await run(stream))

    browser = b"".join(encode_message(e) for e in events)
    assert b"file-private-" not in browser and b"data:audio" not in browser
    assert lookups == ["clip", "clip"]
    assert all(r["model"] == "gpt-6.3-astra" for r in requests)
    original, followup, retry = [r["input"] for r in requests]
    assert followup[0] == original[0]
    assert followup[1]["phase"] == "final_answer"
    assert len(retry) == len(original) == 1
    for index, turn in enumerate((original, retry), 1):
        assert turn[0]["content"][1] == {
            "type": "input_audio",
            source: f"file-private-{index}"
            if source == "file_id"
            else "data:audio/mpeg;base64,SUQz",
        }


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
        ) -> ResponseUserInputContentParam:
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
        ) -> ResponseUserInputContentParam:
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
