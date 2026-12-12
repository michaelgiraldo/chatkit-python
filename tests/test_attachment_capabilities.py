import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock

import pytest
from openai.types.responses import ResponseInputContentParam
from pydantic import AnyUrl

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore, seed_thread
from tests.helpers.server import DEFAULT_CONTEXT, EventServer
from turnspan.agent_input import InputConverter
from turnspan.attachments import (
    AttachmentFileStore,
    AttachmentService,
    DeletingAttachment,
    PendingAttachment,
    PreparedUpload,
    ReadyAttachment,
    UploadRequest,
)
from turnspan.errors import (
    CustomStreamError,
    InvalidOperationError,
    UnsupportedOperationError,
)
from turnspan.events import (
    ErrorEvent,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadStreamEvent,
)
from turnspan.fastapi import process_operation
from turnspan.models import (
    Attachment,
    AttachmentUploadDescriptor,
    FileAttachment,
    InferenceOptions,
    ThreadMetadata,
    UserMessageInput,
    UserMessageItem,
    UserMessageTextContent,
)
from turnspan.protocol import EmptyResult
from turnspan.requests import (
    AttachmentCreateParams,
    AttachmentDeleteParams,
    AttachmentsCreateReq,
    AttachmentsDeleteReq,
    ChatKitReq,
    ThreadAddUserMessageParams,
    ThreadCreateParams,
    ThreadRetryAfterItemParams,
    ThreadsAddUserMessageReq,
    ThreadsCreateReq,
    ThreadsRetryAfterItemReq,
)
from turnspan.server import StreamingResult
from turnspan.store import (
    ConflictError,
    NotFoundError,
)
from turnspan.turns import Turn, TurnState


class DirectFileStore(AttachmentFileStore[RequestContext]):
    def __init__(self):
        self.files: set[str] = set()

    async def verify_upload(
        self, attachment: Attachment, context: RequestContext
    ) -> str | None:
        return attachment.id if attachment.id in self.files else None

    async def delete_attachment(
        self, attachment_id: str, context: RequestContext
    ) -> None:
        self.files.discard(attachment_id)


class UploadGateway(DirectFileStore):
    async def prepare_upload(
        self, request: UploadRequest, context: RequestContext
    ) -> PreparedUpload:
        self.files.add("file-example")
        return PreparedUpload(
            FileAttachment(
                id="file-example", mime_type=request.mime_type, name=request.name
            ),
            AttachmentUploadDescriptor(
                url=AnyUrl("https://example.com/uploads/file-example"), method="PUT"
            ),
        )

    def service(self) -> AttachmentService[RequestContext]:
        return AttachmentService(files=self, prepare_upload=self.prepare_upload)


class AttachmentTestServer(EventServer[RequestContext]):
    async def _run_agent(
        self, turn: Turn[RequestContext]
    ) -> AsyncIterator[ThreadStreamEvent]:
        return
        yield


CREATE_ATTACHMENT = AttachmentsCreateReq(
    params=AttachmentCreateParams(name="example.txt", size=7, mime_type="text/plain")
)
DELETE_ATTACHMENT = AttachmentsDeleteReq(
    params=AttachmentDeleteParams(attachment_id="file-example")
)
CREATE_THREAD = ThreadsCreateReq(
    params=ThreadCreateParams(
        input=UserMessageInput(
            content=[UserMessageTextContent(text="Here is the file.")],
            attachments=["file-example"],
            inference_options=InferenceOptions(),
        )
    )
)


async def test_rejected_attachment_retry_preserves_the_active_branch(tmp_path: Path):
    store = SQLiteStore(tmp_path / "retry.sqlite3")
    server = AttachmentTestServer(store, attachments=UploadGateway().service())
    await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    stream = await server.process(CREATE_THREAD, DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult) and stream.thread_id
    thread = stream.thread_id
    target = next(
        event.item.id
        for event in [event async for event in stream]
        if isinstance(event, ThreadItemDoneEvent)
        and isinstance(event.item, UserMessageItem)
    )
    before = await store.load_thread_items(thread, None, 100, "asc", DEFAULT_CONTEXT)
    await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)
    await store.begin_turn(thread, "existing", DEFAULT_CONTEXT)
    await store.start_turn(thread, "existing", DEFAULT_CONTEXT)
    with pytest.raises(NotFoundError):
        await server.process(
            ThreadsRetryAfterItemReq(
                params=ThreadRetryAfterItemParams(thread_id=thread, item_id=target)
            ),
            DEFAULT_CONTEXT,
        )
    assert (
        await store.load_turn_state(thread, "existing", DEFAULT_CONTEXT)
        is TurnState.RUNNING
    )
    assert (
        await store.load_thread_items(thread, None, 100, "asc", DEFAULT_CONTEXT)
        == before
    )


async def test_direct_upload_store_rejects_two_phase_http_create_and_can_delete(
    tmp_path: Path,
):
    store = SQLiteStore(tmp_path / "direct.sqlite")
    files = DirectFileStore()
    attachment = FileAttachment(
        id="file-example", name="example.txt", mime_type="text/plain"
    )
    files.files.add(attachment.id)

    server = AttachmentTestServer(store, attachments=AttachmentService(files=files))

    await server.register_uploaded_attachment(attachment, DEFAULT_CONTEXT)
    response = await process_operation(server, CREATE_ATTACHMENT, DEFAULT_CONTEXT)

    assert response.status_code == 422
    assert (
        response.body == b'{"detail":"Two-phase attachment uploads are unavailable."}'
    )
    assert await store.load_attachment(
        attachment.id, DEFAULT_CONTEXT
    ) == attachment.model_copy(update={"upload_descriptor": None})
    assert files.files == {attachment.id}

    assert isinstance(
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT), EmptyResult
    )
    assert not files.files
    with pytest.raises(NotFoundError):
        await store.load_attachment(attachment.id, DEFAULT_CONTEXT)


async def test_attachment_record_is_promoted_when_message_is_admitted(tmp_path: Path):
    threads = SQLiteStore(str(tmp_path / "threads.sqlite"))
    uploads = UploadGateway()
    server = AttachmentTestServer(threads, attachments=uploads.service())
    assert not hasattr(server, "attachments")

    result = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(result, FileAttachment)
    attachment = result
    assert uploads.files == {attachment.id}
    pending = await threads.load_attachment_record(attachment.id, DEFAULT_CONTEXT)
    assert isinstance(pending, PendingAttachment)
    assert attachment.upload_descriptor is not None
    assert pending.attachment.upload_descriptor is None

    stream = await server.process(CREATE_THREAD, DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    events = [event async for event in stream]
    thread = next(
        event.thread for event in events if isinstance(event, ThreadCreatedEvent)
    )
    ready = await threads.load_attachment_record(attachment.id, DEFAULT_CONTEXT)
    assert isinstance(ready, ReadyAttachment)
    assert ready.file_reference == attachment.id
    saved_attachment = ready.attachment
    assert saved_attachment.thread_id == thread.id
    items = await threads.load_thread_items(thread.id, None, 10, "asc", DEFAULT_CONTEXT)
    (item,) = items.data
    assert isinstance(item, UserMessageItem)
    assert item.attachments == [saved_attachment]

    result = await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(result, EmptyResult)
    assert uploads.files == set()
    with pytest.raises(NotFoundError):
        await threads.load_attachment(attachment.id, DEFAULT_CONTEXT)
    assert await threads.load_item(thread.id, item.id, DEFAULT_CONTEXT) == item


async def test_delete_uses_claim_identity_for_file_and_record_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    uploads = UploadGateway()
    attachment = FileAttachment(
        id="stored-file-id", mime_type="text/plain", name="example.txt"
    )
    claim = DeletingAttachment(attachment=attachment, claim_id="claim-example")
    begin_deletion = AsyncMock(return_value=claim)
    delete_contents = AsyncMock()
    delete_metadata = AsyncMock()
    monkeypatch.setattr(threads, "begin_attachment_deletion", begin_deletion)
    monkeypatch.setattr(uploads, "delete_attachment", delete_contents)
    monkeypatch.setattr(threads, "finish_attachment_deletion", delete_metadata)
    server = AttachmentTestServer(threads, attachments=uploads.service())

    result = await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    assert isinstance(result, EmptyResult)
    begin_deletion.assert_awaited_once_with(
        DELETE_ATTACHMENT.params.attachment_id, context=DEFAULT_CONTEXT
    )
    delete_contents.assert_awaited_once_with(attachment.id, context=DEFAULT_CONTEXT)
    delete_metadata.assert_awaited_once_with(
        attachment.id, claim.claim_id, context=DEFAULT_CONTEXT
    )


@pytest.mark.parametrize(
    "lookup_error",
    [pytest.param(None, id="missing-record"), pytest.param(OSError, id="lookup-error")],
)
async def test_delete_stops_after_attachment_lookup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lookup_error: type[Exception] | None,
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    uploads = UploadGateway()
    delete_contents = AsyncMock()
    delete_metadata = AsyncMock()
    if lookup_error is not None:
        monkeypatch.setattr(
            threads, "begin_attachment_deletion", AsyncMock(side_effect=lookup_error)
        )
    monkeypatch.setattr(uploads, "delete_attachment", delete_contents)
    monkeypatch.setattr(threads, "finish_attachment_deletion", delete_metadata)
    server = AttachmentTestServer(threads, attachments=uploads.service())

    with pytest.raises(lookup_error or NotFoundError):
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    delete_contents.assert_not_called()
    delete_metadata.assert_not_called()


@pytest.mark.parametrize(
    "delete_error",
    [
        pytest.param(NotFoundError, id="delete-denied"),
        pytest.param(OSError, id="file-error"),
    ],
)
async def test_delete_keeps_metadata_when_file_store_rejects_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delete_error: type[Exception]
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    uploads = UploadGateway()
    server = AttachmentTestServer(threads, attachments=uploads.service())
    attachment = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(attachment, FileAttachment)
    with monkeypatch.context() as patch:
        delete_contents = AsyncMock(side_effect=delete_error)
        delete_metadata = AsyncMock()
        patch.setattr(uploads, "delete_attachment", delete_contents)
        patch.setattr(threads, "finish_attachment_deletion", delete_metadata)

        with pytest.raises(delete_error):
            await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    delete_contents.assert_awaited_once_with(attachment.id, context=DEFAULT_CONTEXT)
    delete_metadata.assert_not_called()
    assert uploads.files == {attachment.id}
    record = await threads.load_attachment_record(attachment.id, DEFAULT_CONTEXT)
    assert isinstance(record, DeletingAttachment)
    assert record.attachment == attachment.model_copy(
        update={"upload_descriptor": None}
    )
    assert (
        await threads.begin_attachment_deletion(attachment.id, DEFAULT_CONTEXT)
        == record
    )
    assert isinstance(
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT), EmptyResult
    )
    assert not uploads.files


async def test_delete_can_resume_after_metadata_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    uploads = UploadGateway()
    server = AttachmentTestServer(threads, attachments=uploads.service())
    attachment = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(attachment, FileAttachment)

    with monkeypatch.context() as patch:
        finish_deletion = AsyncMock(side_effect=OSError("temporary"))
        patch.setattr(threads, "finish_attachment_deletion", finish_deletion)
        with pytest.raises(OSError, match="temporary"):
            await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    assert uploads.files == set()
    reopened = SQLiteStore(tmp_path / "threads.sqlite")
    stored = await reopened.load_attachment_record(attachment.id, DEFAULT_CONTEXT)
    assert isinstance(stored, DeletingAttachment)
    finish_deletion.assert_awaited_once_with(
        attachment.id, stored.claim_id, context=DEFAULT_CONTEXT
    )
    server = AttachmentTestServer(reopened, attachments=uploads.service())
    assert isinstance(
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT), EmptyResult
    )
    with pytest.raises(NotFoundError):
        await threads.load_attachment(attachment.id, DEFAULT_CONTEXT)


async def test_concurrent_sqlite_deletions_share_one_persisted_claim(tmp_path: Path):
    path = tmp_path / "threads.sqlite"
    first, second = SQLiteStore(path), SQLiteStore(path)
    attachment = FileAttachment(
        id="file-example", name="example.txt", mime_type="text/plain"
    )
    await first.create_attachment_record(
        PendingAttachment(attachment=attachment), DEFAULT_CONTEXT
    )

    first_claim, second_claim = await asyncio.gather(
        first.begin_attachment_deletion(attachment.id, DEFAULT_CONTEXT),
        second.begin_attachment_deletion(attachment.id, DEFAULT_CONTEXT),
    )
    assert first_claim == second_claim
    await asyncio.gather(
        first.finish_attachment_deletion(
            attachment.id, first_claim.claim_id, DEFAULT_CONTEXT
        ),
        second.finish_attachment_deletion(
            attachment.id, second_claim.claim_id, DEFAULT_CONTEXT
        ),
    )
    with pytest.raises(NotFoundError):
        await first.load_attachment_record(attachment.id, DEFAULT_CONTEXT)


async def test_sqlite_deletion_claim_blocks_admission_until_matching_finish(
    tmp_path: Path,
):
    store = SQLiteStore(tmp_path / "attachment-claims.sqlite3")
    context = DEFAULT_CONTEXT
    attachment = FileAttachment(
        id="file-example", name="example.txt", mime_type="text/plain"
    )
    ready = ReadyAttachment(attachment=attachment, file_reference="example-verified")
    await store.create_attachment_record(ready, context)
    claim = await store.begin_attachment_deletion(attachment.id, context)
    assert await store.begin_attachment_deletion(attachment.id, context) == claim
    await store.finish_attachment_deletion(attachment.id, "unrelated-claim", context)
    with pytest.raises(ConflictError, match="already reserved"):
        await store.create_attachment_record(ready, context)

    thread = ThreadMetadata(id="example-thread", created_at=datetime.now(UTC))
    message = UserMessageItem(
        id="example-message",
        thread_id=thread.id,
        created_at=thread.created_at,
        content=[UserMessageTextContent(text="Here is the file.")],
        attachments=[attachment.model_copy(update={"thread_id": thread.id})],
        inference_options=InferenceOptions(),
    )
    with pytest.raises(ConflictError, match="attachment is being deleted"):
        await store.begin_turn(
            thread.id,
            "example-turn",
            context,
            create_thread=thread,
            message=message,
            verified_attachments=(ready,),
        )
    with pytest.raises(NotFoundError):
        await store.load_thread(thread.id, context)
    await store.finish_attachment_deletion(attachment.id, claim.claim_id, context)
    with pytest.raises(NotFoundError):
        await store.load_attachment_record(attachment.id, context)


@pytest.mark.parametrize("ready", [False, True])
async def test_deletion_claim_blocks_resolve_and_already_verified_message_admission(
    tmp_path: Path, ready: bool, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "threads.sqlite"
    threads, peer = SQLiteStore(path), SQLiteStore(path)
    uploads = UploadGateway()
    attachment = FileAttachment(
        id="file-example", name="example.txt", mime_type="text/plain"
    )
    verifying = asyncio.Event()
    admit = asyncio.Event()
    removing_file = asyncio.Event()
    finish_removing = asyncio.Event()

    async def prepare_user_message(
        thread: ThreadMetadata, item: UserMessageItem, context: RequestContext
    ) -> UserMessageItem:
        verifying.set()
        await admit.wait()
        return item

    server = AttachmentTestServer(
        threads,
        attachments=uploads.service(),
        prepare_user_message=prepare_user_message,
    )
    deleting_server = AttachmentTestServer(peer, attachments=uploads.service())
    if ready:
        uploads.files.add(attachment.id)
        await server.register_uploaded_attachment(attachment, DEFAULT_CONTEXT)
    else:
        await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)

    original_delete = uploads.delete_attachment

    async def pause_file_deletion(attachment_id: str, context: RequestContext) -> None:
        removing_file.set()
        await finish_removing.wait()
        await original_delete(attachment_id, context)

    monkeypatch.setattr(uploads, "delete_attachment", pause_file_deletion)

    async def try_message() -> None:
        with pytest.raises(ConflictError, match="attachment is being deleted"):
            await server.process(CREATE_THREAD, DEFAULT_CONTEXT)

    async with asyncio.TaskGroup() as tasks:
        waiting_message = tasks.create_task(try_message())
        try:
            await asyncio.wait_for(verifying.wait(), timeout=5)
            deletion = tasks.create_task(
                deleting_server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)
            )
            await asyncio.wait_for(removing_file.wait(), timeout=5)
            assert isinstance(
                await threads.load_attachment_record(attachment.id, DEFAULT_CONTEXT),
                DeletingAttachment,
            )
            verify_upload = AsyncMock(wraps=uploads.verify_upload)
            monkeypatch.setattr(uploads, "verify_upload", verify_upload)
            with pytest.raises(ConflictError, match="attachment is being deleted"):
                await deleting_server.process(CREATE_THREAD, DEFAULT_CONTEXT)
            verify_upload.assert_not_called()
            admit.set()
            await asyncio.wait_for(waiting_message, timeout=5)
            assert not (
                await threads.load_threads(10, None, "asc", DEFAULT_CONTEXT)
            ).data
        finally:
            admit.set()
            finish_removing.set()
    assert isinstance(deletion.result(), EmptyResult)
    assert not uploads.files


@pytest.mark.parametrize("existing_thread", [False, True])
async def test_prepare_user_message_persists_resolved_changes(
    tmp_path: Path, existing_thread: bool
):
    store = SQLiteStore(tmp_path / "prepare.sqlite")
    prepared_messages: list[UserMessageItem] = []

    async def prepare_user_message(
        thread: ThreadMetadata, item: UserMessageItem, context: RequestContext
    ) -> UserMessageItem:
        assert context is DEFAULT_CONTEXT
        assert thread.id == item.thread_id
        (attachment,) = item.attachments
        assert attachment.thread_id == thread.id
        saved = await store.load_attachment(attachment.id, context)
        assert saved.thread_id is None and saved.metadata is None
        if existing_thread:
            items = await store.load_thread_items(thread.id, None, 10, "asc", context)
            assert not items.data
        else:
            with pytest.raises(NotFoundError):
                await store.load_thread(thread.id, context)

        thread.title = "Change to the local snapshot"
        attachment.metadata = {"verified": True}
        item.content = [UserMessageTextContent(text="Prepared message")]
        prepared_messages.append(item)
        return item

    class Converter(InputConverter):
        async def attachment_to_message_content(
            self, attachment: Attachment
        ) -> ResponseInputContentParam:
            assert attachment.metadata == {"verified": True}
            return {"type": "input_text", "text": "verified file"}

    server = AttachmentTestServer(
        store,
        input_converter=lambda context: Converter(),
        attachments=UploadGateway().service(),
        prepare_user_message=prepare_user_message,
    )
    await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    request: ThreadsCreateReq | ThreadsAddUserMessageReq = CREATE_THREAD
    if existing_thread:
        await seed_thread(
            store,
            ThreadMetadata(id="existing", created_at=datetime.now(UTC)),
            DEFAULT_CONTEXT,
        )
        request = ThreadsAddUserMessageReq(
            params=ThreadAddUserMessageParams(
                thread_id="existing", input=CREATE_THREAD.params.input
            )
        )

    stream = await server.process(request, DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    events = [event async for event in stream]
    (prepared,) = prepared_messages
    assert ThreadItemDoneEvent(item=prepared) in events
    assert (
        await store.load_item(prepared.thread_id, prepared.id, DEFAULT_CONTEXT)
        == prepared
    )
    assert (await store.load_thread(prepared.thread_id, DEFAULT_CONTEXT)).title is None
    assert prepared.attachments == [
        await store.load_attachment("file-example", DEFAULT_CONTEXT)
    ]

    retry = await server.process(
        ThreadsRetryAfterItemReq(
            params=ThreadRetryAfterItemParams(
                thread_id=prepared.thread_id, item_id=prepared.id
            )
        ),
        DEFAULT_CONTEXT,
    )
    assert isinstance(retry, StreamingResult)
    async for _ in retry:
        pass
    assert prepared_messages == [prepared]


@pytest.mark.parametrize("existing_thread", [False, True])
@pytest.mark.parametrize("rejection", ["invalid", "stream", "failure"])
async def test_prepare_user_message_rejects_before_writes(
    tmp_path: Path,
    existing_thread: bool,
    rejection: Literal["invalid", "stream", "failure"],
):
    store = SQLiteStore(tmp_path / "rejection.sqlite")

    async def prepare_user_message(
        thread: ThreadMetadata, item: UserMessageItem, context: RequestContext
    ) -> UserMessageItem:
        if rejection == "invalid":
            raise InvalidOperationError("The file cannot be used.")
        if rejection == "stream":
            raise CustomStreamError("The file cannot be used.")
        raise RuntimeError("Synthetic moderation service failure")

    server = AttachmentTestServer(
        store,
        attachments=UploadGateway().service(),
        prepare_user_message=prepare_user_message,
    )
    attachment = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    request: ThreadsCreateReq | ThreadsAddUserMessageReq = CREATE_THREAD
    if existing_thread:
        await store.begin_turn(
            "existing",
            "prior",
            DEFAULT_CONTEXT,
            create_thread=ThreadMetadata(id="existing", created_at=datetime.now(UTC)),
        )
        await store.start_turn(
            "existing",
            "prior",
            DEFAULT_CONTEXT,
        )
        request = ThreadsAddUserMessageReq(
            params=ThreadAddUserMessageParams(
                thread_id="existing", input=CREATE_THREAD.params.input
            )
        )

    if rejection == "stream":
        stream = await server.process(request, DEFAULT_CONTEXT)
        assert isinstance(stream, StreamingResult)
        assert stream.thread_id is stream.turn_id is stream.final_state is None
        assert [event async for event in stream] == [
            ErrorEvent(message="The file cannot be used.", allow_retry=False)
        ]
    elif rejection == "invalid":
        response = await process_operation(server, request, DEFAULT_CONTEXT)
        assert response.status_code == 422
        assert response.body == b'{"detail":"The file cannot be used."}'
    else:
        with pytest.raises(RuntimeError, match="Synthetic moderation service failure"):
            await server.process(request, DEFAULT_CONTEXT)

    assert isinstance(attachment, FileAttachment)
    assert await store.load_attachment(
        "file-example", DEFAULT_CONTEXT
    ) == attachment.model_copy(update={"upload_descriptor": None})
    assert isinstance(
        await store.load_attachment_record("file-example", DEFAULT_CONTEXT),
        PendingAttachment,
    )
    threads = await store.load_threads(10, None, "asc", DEFAULT_CONTEXT)
    assert [thread.id for thread in threads.data] == (
        ["existing"] if existing_thread else []
    )
    if existing_thread:
        assert (
            await store.load_turn_state("existing", "prior", DEFAULT_CONTEXT)
            is TurnState.RUNNING
        )
        items = await store.load_thread_items(
            "existing", None, 10, "asc", DEFAULT_CONTEXT
        )
        assert not items.data


async def test_incomplete_upload_can_be_retried_without_admitting_a_thread(
    tmp_path: Path,
):
    store = SQLiteStore(tmp_path / "threads.sqlite")
    uploads = UploadGateway()
    server = AttachmentTestServer(store, attachments=uploads.service())
    await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    uploads.files.clear()

    with pytest.raises(ConflictError, match="upload is not complete"):
        await server.process(CREATE_THREAD, DEFAULT_CONTEXT)

    assert isinstance(
        await store.load_attachment_record("file-example", DEFAULT_CONTEXT),
        PendingAttachment,
    )
    assert not (await store.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data
    uploads.files.add("file-example")
    stream = await server.process(CREATE_THREAD, DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    assert [event async for event in stream]
    assert isinstance(
        await store.load_attachment_record("file-example", DEFAULT_CONTEXT),
        ReadyAttachment,
    )


async def test_message_insertion_failure_rolls_back_the_attachment_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    store = SQLiteStore(tmp_path / "threads.sqlite")
    server = AttachmentTestServer(store, attachments=UploadGateway().service())
    await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_insert_item", Mock(side_effect=OSError("write failed")))
        with pytest.raises(OSError, match="write failed"):
            await server.process(CREATE_THREAD, DEFAULT_CONTEXT)

    record = await store.load_attachment_record("file-example", DEFAULT_CONTEXT)
    assert isinstance(record, PendingAttachment)
    assert record.attachment.thread_id is None
    assert not (await store.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data


@pytest.mark.parametrize(
    "operation", [CREATE_ATTACHMENT, DELETE_ATTACHMENT, CREATE_THREAD]
)
async def test_disabled_attachments_fail_before_writes(
    tmp_path: Path, operation: ChatKitReq
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    server = AttachmentTestServer(threads)

    with pytest.raises(UnsupportedOperationError, match="Attachments are unavailable"):
        await server.process(operation, DEFAULT_CONTEXT)
    assert (await threads.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data == []
