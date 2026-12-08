from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from chatkit.errors import (
    CustomStreamError,
    InvalidOperationError,
    UnsupportedOperationError,
)
from chatkit.events import (
    ErrorEvent,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadStreamEvent,
)
from chatkit.fastapi import process_operation
from chatkit.models import (
    Attachment,
    FileAttachment,
    InferenceOptions,
    ThreadMetadata,
    UserMessageInput,
    UserMessageItem,
    UserMessageTextContent,
)
from chatkit.requests import (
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
from chatkit.server import ChatKitServer, EmptyResult, StreamingResult
from chatkit.store import (
    AttachmentStore,
    AttachmentStores,
    NotFoundError,
    TwoPhaseAttachmentStore,
)
from chatkit.turns import Turn
from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore
from tests.helpers.server import DEFAULT_CONTEXT


class DirectFileStore(AttachmentStore[RequestContext]):
    def __init__(self):
        self.files: set[str] = set()

    async def delete_attachment(
        self, attachment_id: str, context: RequestContext
    ) -> None:
        self.files.discard(attachment_id)


class UploadGateway(DirectFileStore, TwoPhaseAttachmentStore[RequestContext]):
    async def create_attachment(
        self, input: AttachmentCreateParams, context: RequestContext
    ) -> Attachment:
        self.files.add("file-example")
        return FileAttachment(
            id="file-example", mime_type=input.mime_type, name=input.name
        )


class AttachmentTestServer(ChatKitServer[RequestContext]):
    async def respond(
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


async def test_direct_upload_store_rejects_two_phase_http_create_and_can_delete(
    tmp_path: Path,
):
    store = SQLiteStore(tmp_path / "direct.sqlite")
    files = DirectFileStore()
    attachment = FileAttachment(
        id="file-example", name="example.txt", mime_type="text/plain"
    )
    files.files.add(attachment.id)
    await store.save_attachment(attachment, DEFAULT_CONTEXT)
    server = AttachmentTestServer(
        store, attachments=AttachmentStores(files=files, metadata=store)
    )

    response = await process_operation(server, CREATE_ATTACHMENT, DEFAULT_CONTEXT)

    assert response.status_code == 422
    assert (
        response.body == b'{"detail":"Two-phase attachment uploads are unavailable."}'
    )
    assert await store.load_attachment(attachment.id, DEFAULT_CONTEXT) == attachment
    assert files.files == {attachment.id}

    assert isinstance(
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT), EmptyResult
    )
    assert not files.files
    with pytest.raises(NotFoundError):
        await store.load_attachment(attachment.id, DEFAULT_CONTEXT)


async def test_attachments_use_explicit_metadata_store(tmp_path: Path):
    threads = SQLiteStore(str(tmp_path / "threads.sqlite"))
    metadata = SQLiteStore(str(tmp_path / "metadata.sqlite"))
    uploads = UploadGateway()
    server = AttachmentTestServer(
        threads, attachments=AttachmentStores(files=uploads, metadata=metadata)
    )
    assert not hasattr(server, "attachments")

    result = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(result, FileAttachment)
    attachment = result
    assert uploads.files == {attachment.id}
    assert await metadata.load_attachment(attachment.id, DEFAULT_CONTEXT) == attachment
    with pytest.raises(NotFoundError):
        await threads.load_attachment(attachment.id, DEFAULT_CONTEXT)

    stream = await server.process(CREATE_THREAD, DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    events = [event async for event in stream]
    thread = next(
        event.thread for event in events if isinstance(event, ThreadCreatedEvent)
    )
    saved_attachment = await metadata.load_attachment(attachment.id, DEFAULT_CONTEXT)
    assert saved_attachment.thread_id == thread.id
    items = await threads.load_thread_items(thread.id, None, 10, "asc", DEFAULT_CONTEXT)
    (item,) = items.data
    assert isinstance(item, UserMessageItem)
    assert item.attachments == [saved_attachment]
    assert (await metadata.load_threads(10, None, "asc", DEFAULT_CONTEXT)).data == []

    result = await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(result, EmptyResult)
    assert uploads.files == set()
    with pytest.raises(NotFoundError):
        await metadata.load_attachment(attachment.id, DEFAULT_CONTEXT)


async def test_delete_uses_the_id_resolved_by_the_metadata_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    metadata = SQLiteStore(tmp_path / "attachments.sqlite")
    uploads = UploadGateway()
    attachment = FileAttachment(
        id="stored-file-id", mime_type="text/plain", name="example.txt"
    )
    load_attachment = AsyncMock(return_value=attachment)
    delete_contents = AsyncMock()
    delete_metadata = AsyncMock()
    monkeypatch.setattr(metadata, "load_attachment", load_attachment)
    monkeypatch.setattr(uploads, "delete_attachment", delete_contents)
    monkeypatch.setattr(metadata, "delete_attachment", delete_metadata)
    server = AttachmentTestServer(
        threads, attachments=AttachmentStores(files=uploads, metadata=metadata)
    )

    result = await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    assert isinstance(result, EmptyResult)
    load_attachment.assert_awaited_once_with(
        DELETE_ATTACHMENT.params.attachment_id, context=DEFAULT_CONTEXT
    )
    delete_contents.assert_awaited_once_with(attachment.id, context=DEFAULT_CONTEXT)
    delete_metadata.assert_awaited_once_with(attachment.id, context=DEFAULT_CONTEXT)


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
    metadata = SQLiteStore(tmp_path / "attachments.sqlite")
    uploads = UploadGateway()
    delete_contents = AsyncMock()
    delete_metadata = AsyncMock()
    if lookup_error is not None:
        monkeypatch.setattr(
            metadata, "load_attachment", AsyncMock(side_effect=lookup_error)
        )
    monkeypatch.setattr(uploads, "delete_attachment", delete_contents)
    monkeypatch.setattr(metadata, "delete_attachment", delete_metadata)
    server = AttachmentTestServer(
        threads, attachments=AttachmentStores(files=uploads, metadata=metadata)
    )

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
    metadata = SQLiteStore(tmp_path / "attachments.sqlite")
    uploads = UploadGateway()
    server = AttachmentTestServer(
        threads, attachments=AttachmentStores(files=uploads, metadata=metadata)
    )
    attachment = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(attachment, FileAttachment)
    delete_contents = AsyncMock(side_effect=delete_error)
    delete_metadata = AsyncMock()
    monkeypatch.setattr(uploads, "delete_attachment", delete_contents)
    monkeypatch.setattr(metadata, "delete_attachment", delete_metadata)

    with pytest.raises(delete_error):
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    delete_contents.assert_awaited_once_with(attachment.id, context=DEFAULT_CONTEXT)
    delete_metadata.assert_not_called()
    assert uploads.files == {attachment.id}
    assert await metadata.load_attachment(attachment.id, DEFAULT_CONTEXT) == attachment


async def test_delete_can_resume_after_metadata_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    threads = SQLiteStore(tmp_path / "threads.sqlite")
    metadata = SQLiteStore(tmp_path / "attachments.sqlite")
    uploads = UploadGateway()
    server = AttachmentTestServer(
        threads, attachments=AttachmentStores(files=uploads, metadata=metadata)
    )
    attachment = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    assert isinstance(attachment, FileAttachment)

    with monkeypatch.context() as patch:
        patch.setattr(
            metadata, "delete_attachment", AsyncMock(side_effect=OSError("temporary"))
        )
        with pytest.raises(OSError, match="temporary"):
            await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT)

    assert uploads.files == set()
    assert await metadata.load_attachment(attachment.id, DEFAULT_CONTEXT) == attachment
    assert isinstance(
        await server.process(DELETE_ATTACHMENT, DEFAULT_CONTEXT), EmptyResult
    )
    with pytest.raises(NotFoundError):
        await metadata.load_attachment(attachment.id, DEFAULT_CONTEXT)


@pytest.mark.parametrize("existing_thread", [False, True])
async def test_prepare_user_message_persists_resolved_changes(
    tmp_path: Path, existing_thread: bool
):
    store = SQLiteStore(tmp_path / "prepare.sqlite")
    prepared_messages: list[UserMessageItem] = []

    class PreparingServer(AttachmentTestServer):
        async def prepare_user_message(
            self, thread: ThreadMetadata, item: UserMessageItem, context: RequestContext
        ) -> UserMessageItem:
            assert context is DEFAULT_CONTEXT
            assert thread.id == item.thread_id
            (attachment,) = item.attachments
            assert attachment.thread_id == thread.id
            saved = await store.load_attachment(attachment.id, context)
            assert saved.thread_id is None and saved.metadata is None
            if existing_thread:
                items = await store.load_thread_items(
                    thread.id, None, 10, "asc", context
                )
                assert not items.data
            else:
                with pytest.raises(NotFoundError):
                    await store.load_thread(thread.id, context)

            prepared = item.model_copy(
                update={
                    "attachments": [
                        attachment.model_copy(update={"metadata": {"verified": True}})
                    ],
                    "content": [UserMessageTextContent(text="Prepared message")],
                }
            )
            prepared_messages.append(prepared)
            return prepared

    server = PreparingServer(
        store, attachments=AttachmentStores(files=UploadGateway(), metadata=store)
    )
    await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    request: ThreadsCreateReq | ThreadsAddUserMessageReq = CREATE_THREAD
    if existing_thread:
        await store.save_thread(
            ThreadMetadata(id="existing", created_at=datetime.now(UTC)), DEFAULT_CONTEXT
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
@pytest.mark.parametrize("stream_error", [False, True])
async def test_prepare_user_message_rejects_before_writes(
    tmp_path: Path, existing_thread: bool, stream_error: bool
):
    store = SQLiteStore(tmp_path / "rejection.sqlite")

    class RejectingServer(AttachmentTestServer):
        async def prepare_user_message(
            self, thread: ThreadMetadata, item: UserMessageItem, context: RequestContext
        ) -> UserMessageItem:
            if stream_error:
                raise CustomStreamError("The file cannot be used.", allow_retry=True)
            raise InvalidOperationError("The file cannot be used.")

    server = RejectingServer(
        store, attachments=AttachmentStores(files=UploadGateway(), metadata=store)
    )
    attachment = await server.process(CREATE_ATTACHMENT, DEFAULT_CONTEXT)
    request: ThreadsCreateReq | ThreadsAddUserMessageReq = CREATE_THREAD
    if existing_thread:
        await store.save_thread(
            ThreadMetadata(id="existing", created_at=datetime.now(UTC)), DEFAULT_CONTEXT
        )
        request = ThreadsAddUserMessageReq(
            params=ThreadAddUserMessageParams(
                thread_id="existing", input=CREATE_THREAD.params.input
            )
        )

    if stream_error:
        stream = await server.process(request, DEFAULT_CONTEXT)
        assert isinstance(stream, StreamingResult)
        assert [event async for event in stream] == [
            ErrorEvent(message="The file cannot be used.", allow_retry=True)
        ]
    else:
        with pytest.raises(InvalidOperationError, match="The file cannot be used."):
            await server.process(request, DEFAULT_CONTEXT)

    assert await store.load_attachment("file-example", DEFAULT_CONTEXT) == attachment
    threads = await store.load_threads(10, None, "asc", DEFAULT_CONTEXT)
    assert [thread.id for thread in threads.data] == (
        ["existing"] if existing_thread else []
    )
    if existing_thread:
        items = await store.load_thread_items(
            "existing", None, 10, "asc", DEFAULT_CONTEXT
        )
        assert not items.data


@pytest.mark.parametrize("missing", ["files", "metadata"])
def test_attachment_configuration_rejects_partial_stores(tmp_path: Path, missing: str):
    arguments: dict[str, Any] = {
        "files": UploadGateway(),
        "metadata": SQLiteStore(tmp_path / "attachments.sqlite"),
    }
    arguments[missing] = None
    with pytest.raises(TypeError, match="requires a file store and a metadata store"):
        AttachmentStores(**arguments)


def test_attachment_configuration_rejects_a_shared_delete_implementation(
    tmp_path: Path,
):
    class BothStores(SQLiteStore, AttachmentStore[RequestContext]):
        pass

    shared = BothStores(tmp_path / "attachments.sqlite")
    with pytest.raises(ValueError, match="requires separate file and metadata stores"):
        AttachmentStores(files=shared, metadata=shared)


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
