# Add annotations in assistant messages

ChatKit renders clickable inline citations when assistant text includes `annotations` and rolls every reference into a collapsed **Sources** list beneath each message. You can let the model emit annotations directly or attach sources yourself before streaming the message.

## Use model-emitted citations

When you stream a Responses run through `AgentResponder` or the
`stream_agent_response` helper, ChatKit converts `file_citation`,
`container_file_citation`, and `url_citation` annotations from the OpenAI API
into ChatKit `Annotation` objects and attaches them to streamed message content.

Provide the model with citable evidence via tools to receive citation annotations, most commonly:

- `FileSearchTool` for uploaded documents (emits `file_citation`)
- `WebSearchTool` for live URLs (emits `url_citation`)

Use the default streaming delivery to forward these annotations. The `reviewed_text` delivery mode publishes the final text without annotations.

### Customize how citations are converted

Sometimes the default rendering for model-emitted citations is not very helpful. For example, file citations may not include enough metadata for ChatKit to show a meaningful default title or description. You can pass a custom [`ResponseStreamConverter`](../api/chatkit/agents.md#chatkit.agents.ResponseStreamConverter) and override:

- `file_citation_to_annotation`
- `container_file_citation_to_annotation`
- `url_citation_to_annotation`

Here is a minimal example that enriches file citations with a more helpful title/description using an internal mapping:

```python
from chatkit.agents import ResponseStreamConverter
from chatkit.models import Annotation, FileSource


class MyResponseStreamConverter(ResponseStreamConverter):
    def __init__(self, file_lookup: dict[str, dict[str, str]]):
        super().__init__()
        self._file_lookup = file_lookup

    async def file_citation_to_annotation(self, citation) -> Annotation | None:
        info = self._file_lookup.get(citation.file_id, {})
        filename = info.get("filename") or citation.filename
        if not filename:
            return None

        return Annotation(
            source=FileSource(
                filename=filename,
                title=info.get("title") or filename,
                description=info.get("description"),
            ),
            index=citation.index,
        )


converter = MyResponseStreamConverter(
    file_lookup={
        "file_123": {
            "filename": "q1_report.pdf",
            "title": "Q1 Report",
            "description": "Quarterly performance summary",
        }
    }
)
```

Pass the converter as `AgentResponder(agent, stream_converter=converter)` when
[configuring your responder](respond-to-user-message.md#generate-a-response-using-your-model).
In a [custom responder](respond-to-user-message.md#run-inference-and-stream-events),
pass `converter=converter` to `stream_agent_response`.

You can also return an `EntitySource` instead of a `FileSource` to control the inline label, handle clicks, and customize the popover preview. For more on entity annotations (including `interactive` click/preview hooks), see [Annotating with custom entities](#annotating-with-custom-entities) below.


## Attach sources manually

If you build assistant messages in `respond`, include annotations on each relevant `AssistantMessageContent` item.

```python
from datetime import UTC, datetime
from chatkit.events import ThreadItemDoneEvent
from chatkit.models import (
    Annotation,
    AssistantMessageContent,
    AssistantMessageItem,
    FileSource,
    URLSource,
)

text = "Quarterly revenue grew 12% year over year."
annotations = [
    Annotation(
        source=FileSource(filename="q1_report.pdf", title="Q1 Report"),
        index=len(text) - 1,  # attach near the end of the sentence
    ),
    Annotation(
        source=URLSource(
            url="https://example.com/press-release",
            title="Press release",
        ),
        index=len(text) - 1,
    ),
]

yield ThreadItemDoneEvent(
    item=AssistantMessageItem(
        id=self.store.generate_item_id("message", turn.thread, turn.context),
        thread_id=turn.thread.id,
        created_at=datetime.now(UTC),
        content=[AssistantMessageContent(text=text, annotations=annotations)],
    )
)
```

`index` is the character position to place the footnote marker; re-use the same index when multiple citations support the same claim so the footnote numbers stay grouped.

## Annotating with custom entities

You can attach `EntitySource` items as annotations to show entity references inline in assistant text and in the **Sources** list below the message.

Entity annotations support a few UI-focused fields:

- `icon`: Controls the icon shown for the entity in the default inline/hover UI.
- `label`: Customizes what's shown in the default entity hover header (when you are not rendering a custom preview).
- `inline_label`: Shows a label inline instead of an icon.
- `interactive=True`: Wires the annotation to client-side callbacks (`ChatKitOptions.entities.onClick` and `ChatKitOptions.entities.onRequestPreview`).

```python
from datetime import UTC, datetime
from chatkit.events import ThreadItemDoneEvent
from chatkit.models import (
    Annotation,
    AssistantMessageContent,
    AssistantMessageItem,
    EntitySource,
)

text = "Here are the ACME account details for reference."

annotations = [
    Annotation(
        source=EntitySource(
            id="customer_123",
            title="ACME Corp",
            description="Enterprise plan · 500 seats",
            icon="suitcase",
            label="Customer",
            interactive=True,
            # Free-form data object passed to your client-side entity callbacks
            data={"href": "https://crm.example.com/customers/123"},
        ),
        # `index` controls where the inline marker is placed in the text.
        index=text.index("ACME") + len("ACME"),
    )
]

yield ThreadItemDoneEvent(
    item=AssistantMessageItem(
        id=self.store.generate_item_id("message", turn.thread, turn.context),
        thread_id=turn.thread.id,
        created_at=datetime.now(UTC),
        content=[
            AssistantMessageContent(
                text=text,
                annotations=annotations,
            )
        ],
    )
)
```

For annotations with `interactive=True`, use [`entities.onClick`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onclick) for navigation. Return `{ preview: widget }` with a `Basic` widget, or `{ preview: null }`, from [`entities.onRequestPreview`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onrequestpreview). The browser receives the `data` payload, so include only values the user can see.
