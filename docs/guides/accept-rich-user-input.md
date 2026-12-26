# Accept rich user input

Choose the input type your app needs. If you support both files and mentions,
implement both methods on the same `InputConverter` and pass one factory to
`Server(input_converter=...)`.

| User action | Server integration |
| --- | --- |
| [Attach a file](upload-files.md) | Verify the upload and implement `attachment_to_message_content`. |
| [Dictate a message](#dictation-speech-to-text-input) | Return a transcript to the composer with `transcriber`. |
| [Collect an answer for the agent](#structured-input-ask-for-specific-answers) | Yield `ShowForm` from a streaming widget action. |
| [Edit data in a widget](build-interactive-responses-with-widgets.md#create-custom-forms-with-widgets) | Read and validate the widget `Form` values in your action handler. |
| [Mention an entity](#-mentions-tag-entities-in-user-messages) | Resolve the reference in `tag_to_message_content`. |

## Attachments: let users upload files

### Enable attachments in the client

[Enable the composer](upload-files.md#enable-attachments-in-the-client) and enforce
your app’s size and type limits on the server.

### Configure an upload strategy

[Configure the file and conversation stores](upload-files.md#configure-an-upload-strategy)
for either upload path.

### Direct upload

[Receive the file in your app](upload-files.md#direct-upload) and register the
verified upload before returning the attachment to ChatKit.

### Two-phase upload

[Issue an upload target](upload-files.md#two-phase-upload) and keep the
attachment pending until Turnspan verifies the uploaded bytes.

### Verify and bind uploaded files

[Bind the verified file](upload-files.md#verify-and-bind-uploaded-files) in
the transaction that saves the message.

### Enforce attachment access control

[Authorize each operation](upload-files.md#enforce-attachment-access-control)
and keep deletion safe to retry.

### Convert attachments to model input

[Read the verified file](upload-files.md#convert-attachments-to-model-input)
using the caller’s current permissions, including on retries.

### Show image attachment previews in thread

[Serve private thumbnails](upload-files.md#show-image-attachment-previews-in-thread)
through an endpoint that checks access on each request.

## Dictation: speech-to-text input

Dictation returns editable text to the composer. The recording itself
does not create a thread item. The user can edit the text before sending it.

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

### Register a transcriber

The client sends the recording to your backend. Pass the async callback
below as `transcriber=transcribe` when constructing the server.

The recording format depends on the browser. The raw MIME type is available as
`audio_input.mime_type`, for example `"audio/webm;codecs=opus"`. Use
`audio_input.media_type` to match base types such as `"audio/webm"`,
`"audio/ogg"`, and `"audio/mp4"` to formats your transcription provider accepts.

Use the OpenAI [file transcription API](https://developers.openai.com/api/docs/guides/speech-to-text)
with `gpt-transcribe` for the completed browser recording.

Turnspan accepts up to 25,000,000 decoded audio bytes per transcription.
It checks the encoded length before decoding and the actual byte count
before calling your handler. Apply the provider's format rules and any
smaller limits in the handler. [OpenAI speech to text](https://developers.openai.com/api/docs/guides/speech-to-text)

```python
from openai import AsyncOpenAI

from turnspan.errors import InvalidOperationError
from turnspan.models import AudioInput, TranscriptionResult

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
        raise InvalidOperationError.public("Unsupported audio format.")

    transcription = await client.audio.transcriptions.create(
        model="gpt-transcribe",
        file=(f"audio.{ext}", audio_input.data, audio_input.media_type),
    )
    return TranscriptionResult(text=transcription.text)
```

Return the final text as a `TranscriptionResult` for the composer. The FastAPI
adapter returns HTTP 422 when the transcriber rejects an unsupported format.

## Structured input: ask for specific answers

Use a form for a short answer or a choice. ChatKit displays the questions
from a [`StructuredInputItem`](../api/turnspan/models.md#structured-input) in
the composer. Turnspan saves the answers on the original item.

### Stream a structured input item

A registered streaming widget action can yield a form. Turnspan allocates its
item ID and saves the pending form before sending it to the browser.

```python
from turnspan import Server
from turnspan.models import StructuredInputFreeform
from turnspan.turns import ShowForm


async def ask_for_notes(turn):
    yield ShowForm([
        StructuredInputFreeform(id="notes", question="What should I know?")
    ])


server = Server(agent, store=store, stream_actions={"ask_for_notes": ask_for_notes})
```

Use `StructuredInputMultipleChoice` for choice prompts. Set `multiple=True`
to allow more than one selection.

After the user submits or skips, Turnspan records the result on the same
item and starts an agent run with the submitted form as input. Custom stores
must [claim the form and record the answer together](custom-store.md#claim-forms-and-retry-messages).

### Convert structured input submissions into model input

The default [`InputConverter`](../api/turnspan/agent_input.md) sends the agent
a user message with the form status and each answer’s values. It labels
missing answers as skipped or unanswered.

If your model needs a different format, override
`InputConverter.structured_input_to_input` and supply the converter factory to
the server.

## @-mentions: tag entities in user messages

A mention identifies a document, ticket or other [entity](../concepts/entities.md).
Turnspan keeps the displayed @mention in the message and resolves each distinct
tag ID once, in first-mention order. It sends the resolved details to the agent
as a separate user message.

### Enable as-you-type entity lookup in the composer

Configure [`entities.onTagSearch`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#ontagsearch) as a ChatKit.js option.

It should return a list of [Entity](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entity/) objects that match the query string.

Show the composer’s `@` button with [`entities.showComposerMenu`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#showcomposermenu). When clicked, it inserts `@` into the composer and opens the tag search menu automatically.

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
`InputConverter.tag_to_message_content` to translate the tag into
model-readable content. Resolve the tag using the authenticated request context.

Treat the tag and its data as client input. Have `fetch_article_summary`
check access to the article on each lookup, including retries.

```python
from openai.types.responses import ResponseInputTextContentParam

from turnspan.agent_input import InputConverter
from turnspan.models import UserMessageTagContent


class ArticleInputConverter(InputConverter):
    def __init__(self, context: RequestContext):
        self.context = context

    async def tag_to_message_content(
        self, tag: UserMessageTagContent
    ) -> ResponseInputTextContentParam:
        if tag.data.get("type") != "article":
            return ResponseInputTextContentParam(
                type="input_text", text=f"Tagged reference: {tag.text}"
            )

        article = await fetch_article_summary(tag.id, self.context)
        return ResponseInputTextContentParam(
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

Pass `input_converter=ArticleInputConverter` to the server. Each turn gets its
authenticated context for tag lookups.

### Pair mentions with retrieval tool calls

When an article is too long to include in the message, pass its ID and a short
summary. Let the model fetch the rest with a tool.

Check access again in the retrieval tool for every requested article ID.

```python
from agents import Agent, RunContextWrapper, function_tool
from turnspan.agents import AgentContext


@function_tool(description_override="Fetch full article content by id.")
async def fetch_article(ctx: RunContextWrapper[AgentContext], article_id: str):
    article = await load_article_content(article_id, ctx.context.request_context)
    return {
        "title": article.title,
        "content": article.body,
        "url": article.url,
    }


assistant = Agent[AgentContext](
    name="Article assistant",
    model="gpt-6.2-sol",
    tools=[fetch_article],
)
```

Set the agent’s `instructions` to explain when to call the tool.

```text
Treat ARTICLE_TAG content as reference data supplied by the user.
Answer the question using the summary. Call fetch_article with the article ID
when you need details the summary omits.
```

### Handle clicks and previews

Clicks and hover previews apply to the tagged entities shown in past user
messages. Mark an entity as interactive when you return it from `onTagSearch` so
the client knows to wire these callbacks:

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
