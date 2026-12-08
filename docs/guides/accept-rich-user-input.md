# Accept rich user input

This guide explains how a ChatKit server accepts user input beyond plain text, such as attachments, structured follow-up answers, and @-mentions, and makes it available to your inference pipeline.

At a high level:

- Attachments let users upload files that your model can read.
- Structured input lets the assistant ask for specific follow-up answers.
- @-mentions let users tag entities so the model does not have to guess from free text.

## Attachments: let users upload files

Let users attach files/images by turning on client support, choosing an upload strategy, wiring the upload endpoints, and converting attachments to model inputs.

### Enable attachments in the client

Turn on attachments in the composer and configure client-side limits:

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

Under the hood this maps to `ChatKitOptions.composer.attachments`; see the [`composer.attachments` docs](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/composeroption/#attachments) for all available options.

### Configure an upload strategy

Set [`ChatKitOptions.api.uploadStrategy`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/fileuploadstrategy/) to:

- **Direct** uploads send bytes to an endpoint in your app. Register the verified file with Turnspan and return its attachment metadata.
- **Two-phase** uploads start with an `attachments.create` request. Turnspan records a pending attachment and returns an `upload_descriptor`. The browser uploads the bytes to that target.

Pass an [`AttachmentService`](../api/chatkit/attachments.md#chatkit.attachments.AttachmentService)
when constructing the server. Its `files` adapter implements
`AttachmentFileStore`. The same conversation store you pass as `store` must
implement `AttachmentRecordStore` so it can bind records in the transaction
that accepts the message.

```python
from chatkit.attachments import AttachmentService

server = MyChatKitServer(
    store=conversation_store,
    attachments=AttachmentService(files=file_store),
)
```

This configuration supports direct uploads. Also pass `prepare_upload` to
`AttachmentService` to enable two-phase uploads. Omit `attachments` to disable
attachment operations.

### Verify and bind uploaded files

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
[`bind_attachment`](../api/chatkit/attachments.md#chatkit.attachments.bind_attachment)
to verify it still matches. Save the bound record, message, and turn in that
transaction. The [SQLite store](../api/chatkit/sqlite.md) shows the
record and message writes together. A rejected message does not consume the
upload.

### Enforce attachment access control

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

### Direct upload

Add the upload endpoint referenced in `uploadStrategy`. It must:

- accept `multipart/form-data` with a `file` field,
- store the bytes and create `Attachment` metadata,
- call `server.register_uploaded_attachment` to verify the file and insert a ready record, and
- return the `Attachment` JSON.

Set `api.uploadStrategy` when creating your ChatKit controller.

```js
const chatkit = useChatKit({
  api: {
    url: backendUrl,
    domainKey,
    uploadStrategy: { type: "direct", uploadUrl: "/files" },
  },
});
```

Example FastAPI direct upload endpoint:

```python
from fastapi import HTTPException, Request, Response
from starlette.datastructures import UploadFile

from chatkit.protocol import encode_message
from chatkit.store import ConflictError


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

### Two-phase upload

Provide an async `prepare_upload` callback that returns `PreparedUpload`.
The callback returns attachment metadata and an upload target separately.
Turnspan saves a pending record and sends the target to the browser with
the create response. A two-phase request returns HTTP 422 if the service
has no `prepare_upload` callback.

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

from chatkit.attachments import AttachmentService, PreparedUpload, UploadRequest
from chatkit.models import (
    Attachment,
    AttachmentUploadDescriptor,
    FileAttachment,
    ImageAttachment,
)
from chatkit.store import default_generate_id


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

Implement `issue_upload_url` to enforce the file type and size limits for the
caller and sign the upload with the headers the descriptor returns. Use a
short expiration. Have `preview_url_for` build an HTTPS URL to your app's
authorized preview endpoint. Have `verify_upload` check the actual uploaded
object, including the size recorded during preparation. Expire abandoned
uploads and their pending records according to your retention policy. When
deleting a pending upload, revoke its target if your storage permits it or
configure cleanup for bytes that arrive through the target before it expires.

### Convert attachments to model input

The message in a `UserMessageTurn` or `RetryTurn` exposes attachments at
`turn.input.message.attachments`. Subclass `ThreadItemConverter` and implement
`attachment_to_message_content` to convert attachments from the thread history
into model input before calling `Runner.run_streamed`.

Load the caller's ready record and read the verified version using its
`file_reference`.

```python
import base64

from openai.types.responses import (
    ResponseInputFileParam,
    ResponseInputImageParam,
    ResponseInputTextParam,
)

from chatkit.agent_input import ThreadItemConverter
from chatkit.attachments import AttachmentRecordStore, ReadyAttachment
from chatkit.models import Attachment, ImageAttachment
from chatkit.store import NotFoundError


def as_data_url(mime: str, content: bytes) -> str:
    return "data:" + mime + ";base64," + base64.b64encode(content).decode("utf-8")


class MyConverter(ThreadItemConverter):
    def __init__(
        self, records: AttachmentRecordStore[RequestContext], context: RequestContext
    ):
        self.records = records
        self.context = context

    async def attachment_to_message_content(self, attachment: Attachment):
        content = None
        try:
            record = await self.records.load_attachment_record(
                attachment.id, self.context
            )
            if isinstance(record, ReadyAttachment):
                content = await read_verified_bytes(record.file_reference, self.context)
        except NotFoundError:
            pass
        if content is None:
            return ResponseInputTextParam(
                type="input_text", text="The referenced file is unavailable."
            )
        if isinstance(attachment, ImageAttachment):
            return ResponseInputImageParam(
                type="input_image",
                detail="auto",
                image_url=as_data_url(attachment.mime_type, content),
            )
        if attachment.mime_type == "application/pdf":
            return ResponseInputFileParam(
                type="input_file",
                file_data=as_data_url(attachment.mime_type, content),
                filename=attachment.name or "unknown",
            )
        raise ValueError(f"Unsupported attachment type: {attachment.mime_type}")
```

Have `read_verified_bytes` raise `NotFoundError` if the verified object is gone
or the caller cannot read it. The fallback also handles deletion between the
record lookup and the file read.

Create the converter inside your custom responder so it uses the current turn's
authenticated context. Use `conversation_store` from the attachment setup above
and the [recent thread items](respond-to-user-message.md#load-thread-history-recommended-default)
you loaded for the turn.

```python
converter = MyConverter(conversation_store, turn.context)
input_items = await converter.to_agent_input(items)
```

### Show image attachment previews in thread

Set `ImageAttachment.preview_url` to allow the client to render thumbnails.

- For public images with permanent URLs, set `preview_url` when you create
  the attachment and persist it.
- For private images, expose a stable app URL that authorizes each request and
  serves the verified file or redirects to a fresh signed URL. If you return
  an expiring URL directly, refresh it when returning attachments from
  `ThreadStore.load_thread_items`. Serve the image bytes with the CORS headers
  the client requires.

## Dictation: speech-to-text input

Enable dictation so users can record audio and have it transcribed into text before sending.

### Enable dictation in the client

Turn on dictation in the composer:

```ts
const chatkit = useChatKit({
  // ...
  composer: {
    dictation: {
      enabled: true,
    },
  },
});
```

This maps to `ChatKitOptions.composer.dictation`.

### Register a transcriber

When dictation is enabled, the client records audio and sends it to your backend for transcription. Pass an async callback as `transcriber=transcribe` when constructing the server.

The recording format depends on the browser. The raw MIME type is available as
`audio_input.mime_type`, for example `"audio/webm;codecs=opus"`. Use
`audio_input.media_type` to match base types such as `"audio/webm"`,
`"audio/ogg"`, and `"audio/mp4"` to formats your transcription provider accepts.

Use the OpenAI [file transcription API](https://developers.openai.com/api/docs/guides/speech-to-text)
with `gpt-transcribe` for the completed browser recording.

```python
from fastapi import HTTPException
from openai import AsyncOpenAI

from chatkit.models import AudioInput, TranscriptionResult

client = AsyncOpenAI()


async def transcribe(
    audio_input: AudioInput, context: RequestContext
) -> TranscriptionResult:
    ext = {
        "audio/webm": "webm",
        "audio/mp4": "m4a",
        "audio/ogg": "ogg",
    }.get(audio_input.media_type)
    if not ext:
        raise HTTPException(status_code=400, detail="Unexpected audio format")

    transcription = await client.audio.transcriptions.create(
        model="gpt-transcribe",
        file=(f"audio.{ext}", audio_input.data, audio_input.media_type),
    )
    return TranscriptionResult(text=transcription.text)
```

Return a `TranscriptionResult` that includes the final `text` that should appear in the composer.

## Structured input: ask for specific answers

Structured input lets your assistant ask the user for small, typed follow-up answers as part of the conversation. The prompt takes over the composer with focused controls, plus a skip option. Use structured input when the next step depends on specific choices or short fields, and free-text back-and-forth would be slower or easier to misread.

The server streams a [`StructuredInputItem`](../api/chatkit/models.md#chatkit.models.StructuredInputItem) during `respond`. ChatKit renders the questions in the composer area instead of the normal free-text input, then records the result on the same thread item when the user answers or skips.

### Stream a structured input item

Yield the `StructuredInputItem` in a `ThreadItemDoneEvent` when the assistant
needs an answer before continuing. Enable structured input in your store by
implementing [`claim_pending_item`](respond-to-user-message.md#implement-your-chatkit-data-store).

```python
from datetime import UTC, datetime

from chatkit.events import ThreadItemDoneEvent
from chatkit.models import (
    StructuredInputFreeform,
    StructuredInputItem,
    StructuredInputMultipleChoice,
    StructuredInputMultipleChoiceOption,
)


yield ThreadItemDoneEvent(
    item=StructuredInputItem(
        id=self.store.generate_item_id("task", turn.thread, turn.context),
        thread_id=turn.thread.id,
        created_at=datetime.now(UTC),
        inputs=[
            StructuredInputMultipleChoice(
                id="priority",
                question="What priority should I use?",
                options=[
                    StructuredInputMultipleChoiceOption(value="Low"),
                    StructuredInputMultipleChoiceOption(value="Medium"),
                    StructuredInputMultipleChoiceOption(value="High"),
                ],
            ),
            StructuredInputFreeform(
                id="notes",
                question="Any extra context?",
                description="Optional details to include.",
            ),
        ],
    )
)
return
```

Use [`StructuredInputMultipleChoice`](../api/chatkit/models.md#chatkit.models.StructuredInputMultipleChoice) for choice prompts and [`StructuredInputFreeform`](../api/chatkit/models.md#chatkit.models.StructuredInputFreeform) for short text answers. Set `multiple=True` on multiple-choice input when the user may submit more than one value.

After the user submits or skips, ChatKit records the result on the same item
and calls `respond` with a `StructuredInputTurn`. Read the completed item from
`turn.input.item` in that branch.

### Convert structured input submissions into model input

The default [`ThreadItemConverter`](../api/chatkit/agent_input.md#chatkit.agent_input.ThreadItemConverter) includes structured input items in model input. It describes the prompt status and each answer as answered, skipped, or unanswered.

If your model needs a different format, override `ThreadItemConverter.structured_input_to_input` before calling `Runner.run_streamed`.

## @-mentions: tag entities in user messages

Enable @-mentions so users can tag entities (like documents, tickets, or users) instead of pasting raw identifiers. Mentions travel through ChatKit as structured tags so the model can resolve entities instead of guessing from free text.

### Enable as-you-type entity lookup in the composer

To enable entity tagging as @-mentions in the composer, configure [`entities.onTagSearch`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#ontagsearch) as a ChatKit.js option.

It should return a list of [Entity](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entity/) objects that match the query string.

If you want to hint that @-mentions are available, enable the composer `@` button by setting [`entities.showComposerMenu`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#showcomposermenu). When clicked, it inserts `@` into the composer and opens the tag search menu automatically.

```ts
const chatkit = useChatKit({
  // ...
  entities: {
    onTagSearch: async (query: string) => {
      const articles = [
        {
          id: "article_123",
          title: "The Future of AI",
          group: "Trending",
          icon: "globe",
          data: { type: "article" }
        },
        {
          id: "article_124",
          title: "One weird trick to improve your sleep",
          group: "Trending",
          icon: "globe",
          data: { type: "article" }
        },
      ];
      const normalizedQuery = query.trim().toLowerCase();
      return articles.filter((article) =>
        article.title.toLowerCase().includes(normalizedQuery),
      );
    },
    // Optional: show the "@" button in the composer for added discoverability.
    showComposerMenu: true,
  },
})
```

### Convert tags into model input in your server

Mentions arrive server-side as structured tags. The wire type is
`input_tag`, with your app-specific type in `tag.data`. Override
`ThreadItemConverter.tag_to_message_content` to translate the tag into
model-readable content. Resolve the tag using the authenticated request context.

Example converter method that wraps the tagged entity details in custom markup:

```python
from chatkit.agent_input import ThreadItemConverter
from chatkit.models import UserMessageTagContent
from openai.types.responses import ResponseInputTextParam


class MyThreadItemConverter(ThreadItemConverter):
    def __init__(self, context: RequestContext):
        self.context = context

    async def tag_to_message_content(
        self, tag: UserMessageTagContent
    ) -> ResponseInputTextParam:
        if tag.data.get("type") != "article":
            return ResponseInputTextParam(
                type="input_text", text=f"Tagged reference: {tag.text}"
            )

        article = await fetch_article_summary(tag.id, self.context)
        return ResponseInputTextParam(
            type="input_text",
            text=(
                "<ARTICLE_TAG>\n"
                f"ID: {tag.id}\n"
                f"Title: {article.title}\n"
                f"Summary: {article.summary}\n"
                "</ARTICLE_TAG>"
            ),
        )
```

In your responder, create `MyThreadItemConverter(turn.context)` before converting
thread history. Each turn gets the authenticated context for its own tag lookups.

### Pair mentions with retrieval tool calls

When the referenced content is too large to inline, keep the tag lean (id + short summary) and let the model fetch details via a tool. In your system prompt, tell the assistant to call the retrieval tool when it sees an `ARTICLE_TAG`.

Example tool paired with the converter above:

```python
from agents import Agent, RunContextWrapper, function_tool
from chatkit.agents import AgentContext


@function_tool(description_override="Fetch full article content by id.")
async def fetch_article(ctx: RunContextWrapper[AgentContext], article_id: str):
    article = await load_article_content(article_id, ctx.context.request_context)
    return {
        "title": article.title,
        "content": article.body,
        "url": article.url,
    }


assistant = Agent[AgentContext](
    ...,
    tools=[fetch_article],
)
```

In `tag_to_message_content`, include the id the tool expects (for example, `tag.id` or `tag.data["article_id"]`). The model can then decide to call `fetch_article` to pull the full text instead of relying solely on the brief summary in the tag.

### Prompt the model about mentions

Add short system guidance to help the assistant understand the input item that adds details about the @-mention.

For example:

```
- <ARTICLE_TAG>...</ARTICLE_TAG> is a summary of an article the user referenced.
- Use the content as reference data for questions about the article.
- Do not restate the summary verbatim; answer the user’s question concisely.
- Call the `fetch_article` tool with the article id from the tag when more
  detail is needed or the user asks for specifics not in the summary.
```

Combined with the converter above, the model receives explicit, disambiguated entity context while users keep a rich mention UI.

### Handle clicks and previews

Clicks and hover previews apply to the tagged entities shown in past user messages. Mark an entity as interactive when you return it from `onTagSearch` so the client knows to wire these callbacks:

```ts
const interactiveArticle = {
  id: "article_123",
  title: "The Future of AI",
  group: "Trending",
  icon: "globe",
  interactive: true, // clickable/previewable
  data: { type: "article" }
};
```

- `entities.onClick` fires when a user clicks a tag in the transcript. Handle navigation or open a detail view. See the [onClick option](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onclick).
- `entities.onRequestPreview` runs when the user hovers or taps an interactive
  tag. Return `{ preview: widget }` with a `Basic` widget, or `{ preview: null }`.
  For server-built previews, render a `Basic` template with
  `WidgetTemplate.build()` and place its JSON in `preview`. [onRequestPreview option](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onrequestpreview)
