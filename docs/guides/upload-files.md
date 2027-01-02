# Upload files

Choose one upload path. Both paths require an authenticated file store, a
conversation store for attachment records, and a converter that reads the
verified file for the agent.

| Path | Choose it when | When Turnspan verifies the bytes |
| --- | --- | --- |
| [Direct upload](#direct-upload) | Your app receives the file in a multipart request. | When the app calls `register_uploaded_attachment`. |
| [Two-phase upload](#two-phase-upload) | The browser uploads to a separate target such as object storage. | When a message first references the pending attachment. |

## Enable attachments in the client

Enable attachments in the composer. Enforce size and type limits on the server too.

```ts
const chatkit = useChatKit({
  // ...
  composer: {
    attachments: {
      enabled: true,
      // configure accepted MIME types, count, and size limits here
    },
  },
});
```

See [composer attachment options](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/composeroption/#attachments)
for client-side limits.

## Configure an upload strategy

Set [`api.uploadStrategy`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/fileuploadstrategy/)
in the client as shown in the example for your upload path below.

Pass an [`AttachmentService`](../api/turnspan/attachments.md#attachment-service)
when constructing the server. Its `files` adapter implements
`AttachmentFileStore`. The same conversation store you pass as `store` must
inherit from `AttachmentRecordStore` so it can bind records in the transaction
that accepts the message.

```python
from turnspan.attachments import AttachmentService

attachment_service = AttachmentService(files=file_store)
```

This service handles direct uploads. Pass `prepare_upload` as well to enable
two-phase uploads. [Wire the service and converter together](#convert-attachments-to-model-input)
before sending a message with a file. Omit `attachments` from `Server` to
disable attachment operations.

## Verify and bind uploaded files

`AttachmentFileStore.verify_upload` checks that the authenticated caller's
uploaded bytes are present and meet your file type and size policy. Return an
immutable reference to the verified bytes, such as a versioned object key.
Return `None` while the bytes are unavailable. Keep the reference in the
server-side `ReadyAttachment` record.

When a message references a pending attachment, Turnspan verifies the upload
before admitting the message. A missing upload returns HTTP 409 with the
FastAPI adapter. For a ready record, Turnspan uses its stored file reference.
In `begin_turn`, reload each owner-scoped record inside the admission
transaction and use
[`bind_attachment`](../api/turnspan/attachments.md#binding-to-messages)
to verify it still matches. Save the bound record, message, and turn in that
transaction. The [SQLite store](../api/turnspan/sqlite.md) already handles
these writes. A file stays unbound if `prepare_user_message` rejects its
first message. A model or conversion failure after acceptance leaves
the message and binding in place.

## Enforce attachment access control

Use the authenticated request context to authorize reads and writes in both
stores and in any upload or preview endpoints. Only return IDs, bytes, or
signed URLs to authorized callers.

To delete an attachment, the conversation store authorizes the operation and
uses `begin_attachment_deletion` to save a `DeletingAttachment` record before
Turnspan calls `AttachmentFileStore.delete_attachment`. Message admission
rejects that record. After file cleanup, `finish_attachment_deletion` removes
the record only if the claim ID still matches.

A cleanup failure leaves the record marked as deleting. A retry reuses the
same claim. Allow an authorized retry to succeed when the bytes are already
absent. Use an attachment ID for only one upload. Deleting a file linked to a
thread leaves its attachment snapshot in the saved message. Apply any stricter
app policy before marking the record for deletion.

Deleting a thread in SQLite leaves its attachment records and file contents
in place. Plan cleanup for both. Deleting an attachment also leaves any bytes
already sent to the agent in [model history](../concepts/model-memory.md).

## Direct upload

Point the client at your app’s upload endpoint.

```js
const chatkit = useChatKit({
  api: {
    url: backendUrl,
    domainKey,
    uploadStrategy: { type: "direct", uploadUrl: "/files" },
  },
});
```

The endpoint accepts a multipart `file`, stores the bytes and registers
the resulting attachment. Use `encode_message` to omit private metadata
from the JSON sent to the browser.

```python
from fastapi import HTTPException, Request, Response
from starlette.datastructures import UploadFile

from turnspan.errors import ConflictError
from turnspan.protocol import encode_message


@app.post("/files")
async def upload_file(request: Request) -> Response:
    context = await authenticate(request)
    async with request.form() as form:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(status_code=400, detail="Expected a file upload.")
        attachment = await upload_to_blob_store(file, context)
    try:
        registered = await server.register_uploaded_attachment(attachment, context)
    except ConflictError as error:
        raise HTTPException(
            status_code=409, detail="Upload could not be verified."
        ) from error

    return Response(
        content=encode_message(registered),
        media_type="application/json",
    )
```

Install `python-multipart` in your app to parse this form. Apply your
server-side size and MIME type limits in `upload_to_blob_store`. Use a fresh
attachment ID for each new upload. Keep a way to reclaim uploaded files whose
record was never registered.

Send filenames and text fields as UTF-8. [Starlette 1.11](https://github.com/Kludex/starlette/releases/tag/1.11.0)
ignores the outer multipart `charset` and falls back to Latin-1 when a
value cannot be decoded as UTF-8. This does not change the uploaded file bytes.

## Two-phase upload

Provide an async `prepare_upload` callback that returns `PreparedUpload`.
The callback returns attachment metadata and an upload target separately.
Turnspan saves a pending record and sends the target to the browser with
the `attachments.create` response. Without this callback, the FastAPI
adapter returns HTTP 422 for the create request.

Set `api.uploadStrategy` to use two-phase uploads.

```js
const chatkit = useChatKit({
  api: {
    url: backendUrl,
    domainKey,
    uploadStrategy: { type: "two_phase" },
  },
});
```

This callback issues a signed `PUT` URL and gives images a separate preview URL.

```python
from pydantic import AnyUrl

from turnspan.attachments import AttachmentService, PreparedUpload, UploadRequest
from turnspan.models import (
    Attachment,
    AttachmentUploadDescriptor,
    FileAttachment,
    ImageAttachment,
)
from turnspan.store import default_generate_id


async def prepare_upload(
    upload: UploadRequest, context: RequestContext
) -> PreparedUpload:
    attachment_id = default_generate_id("attachment")
    upload_url = await issue_upload_url(attachment_id, upload, context)
    metadata = {"expected_size": upload.size}
    attachment: Attachment
    if upload.mime_type.startswith("image/"):
        attachment = ImageAttachment(
            id=attachment_id,
            mime_type=upload.mime_type,
            name=upload.name,
            metadata=metadata,
            preview_url=AnyUrl(preview_url_for(attachment_id)),
        )
    else:
        attachment = FileAttachment(
            id=attachment_id,
            mime_type=upload.mime_type,
            name=upload.name,
            metadata=metadata,
        )
    return PreparedUpload(
        attachment=attachment,
        target=AttachmentUploadDescriptor(
            url=AnyUrl(upload_url),
            method="PUT",
            headers={"Content-Type": upload.mime_type},
        ),
    )


attachment_service = AttachmentService(files=file_store, prepare_upload=prepare_upload)
```

Pass this `attachment_service` to `Server(attachments=...)`. Implement
`issue_upload_url` to enforce file type and size limits for the caller and
sign the upload with the headers the descriptor returns. Use a
short expiration. Have `preview_url_for` build an HTTPS URL to your app's
authorized preview endpoint. Have `verify_upload` check the actual uploaded
object, including the size recorded during preparation. Expire abandoned
uploads and their pending records according to your retention policy. When
deleting a pending upload, revoke its target if your storage permits it or
configure cleanup for bytes that arrive through the target before it expires.

## Convert attachments to model input

Override `InputConverter.attachment_to_message_content` to read the caller’s
verified file. For a new message, Turnspan runs the converter after accepting
the message. On [retry](../concepts/model-memory.md#retry-a-message), it runs
the converter **before staging the replacement**.
Raise `NotFoundError` if the verified bytes disappear or the caller loses
access. Returning placeholder text would allow the retry to proceed without
the file.

```python
import base64

from openai.types.responses import (
    ResponseInputFileContentParam,
    ResponseInputImageContentParam,
    ResponseUserInputContentParam,
)

from turnspan.agent_input import InputConverter
from turnspan.attachments import AttachmentRecordStore, ReadyAttachment
from turnspan.errors import NotFoundError, UnsupportedOperationError
from turnspan.models import Attachment, ImageAttachment


def as_data_url(mime: str, content: bytes) -> str:
    return "data:" + mime + ";base64," + base64.b64encode(content).decode("utf-8")


class MyConverter(InputConverter):
    def __init__(
        self, records: AttachmentRecordStore[RequestContext], context: RequestContext
    ):
        self.records = records
        self.context = context

    async def attachment_to_message_content(
        self, attachment: Attachment
    ) -> ResponseUserInputContentParam:
        record = await self.records.load_attachment_record(attachment.id, self.context)
        if not isinstance(record, ReadyAttachment) or record.attachment != attachment:
            raise NotFoundError("Attachment unavailable.")
        content = await read_verified_bytes(record.file_reference, self.context)
        if isinstance(attachment, ImageAttachment):
            return ResponseInputImageContentParam(
                type="input_image",
                detail="auto",
                image_url=as_data_url(attachment.mime_type, content),
            )
        if attachment.mime_type == "application/pdf":
            return ResponseInputFileContentParam(
                type="input_file",
                file_data=as_data_url(attachment.mime_type, content),
                filename=attachment.name or "unknown",
            )
        raise UnsupportedOperationError.public("Unsupported attachment type.")
```

Have `read_verified_bytes` raise `NotFoundError` if the verified object is gone
or the caller cannot read it. Limit uploads to file types your converter and
model support. This example handles images and PDFs.

Pass both the upload service and the converter to the same server. The service
verifies the uploaded bytes. The converter reads the verified file
using the authenticated context when the agent needs its contents.

```python
from turnspan import Server

server = Server(
    agent,
    store=conversation_store,
    attachments=attachment_service,
    input_converter=lambda context: MyConverter(conversation_store, context),
)
```

### Manage files referenced by ID

If your app uploads a PDF to the
[OpenAI Files API](https://developers.openai.com/api/reference/resources/files/methods/create),
use `purpose="user_data"` and pass the returned `id` as `file_id` in the
`input_file` part. These files persist until deleted by default. Set `expires_after` at
upload time for automatic deletion, or have your app delete the provider
copy when access ends.

[Local model history](../concepts/model-memory.md) can replay a saved
`file_id` on a follow-up without calling the converter again. After deletion
or expiry, remove the stale reference from model input or start a new thread
with a newly authorized upload.

### Send a recording to the model

Use [ChatKit dictation](accept-rich-user-input.md#dictation-speech-to-text-input)
when the visitor wants to edit a transcript. Use an attachment and
[Responses audio input](https://developers.openai.com/api/docs/guides/audio-understanding)
when the model needs to hear the recording itself.

For GPT-6.3 Astra, return an audio part from `attachment_to_message_content`.
After checking the caller's access, resolve the verified file to its OpenAI
Files API ID. The ChatKit attachment ID identifies a different record.

```python
from openai.types.responses import ResponseInputAudioFileParam


def audio_part(verified_file_id: str) -> ResponseInputAudioFileParam:
    return {"type": "input_audio", "file_id": verified_file_id}
```

For inline audio, supply `audio_url` with a supported base64 data URL
instead of `file_id`. [Saved model history](../concepts/model-memory.md)
includes that URL and its audio bytes. A follow-up reuses saved input.
Retrying the original message runs the converter again.

A [video reference](https://developers.openai.com/api/docs/guides/tools-video-understanding)
also requires a matching `video_read` tool. The pinned Agents SDK has no
built-in registration for it. A video file ID alone cannot enable frame
inspection. Avoid injecting a tool list through `extra_body`. It can
replace the agent’s other tools, so [Turnspan rejects it](../concepts/model-memory.md#set-provider-options).

## Show image attachment previews in thread

`ImageAttachment` requires a `preview_url` for thumbnails.

- For public images with permanent URLs, set `preview_url` when you create
  the attachment and persist it.
- For private images, expose a stable app URL that authorizes each request and
  serves the verified file or redirects to a fresh signed URL. If you return
  an expiring URL directly, refresh it when returning attachments from
  `ThreadStore.load_thread_items`. Serve the image bytes with the CORS headers
  the client requires.
