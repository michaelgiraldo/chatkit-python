# Add annotations in assistant messages

ChatKit renders clickable inline citations when assistant text includes `annotations` and rolls every reference into a collapsed **Sources** list beneath each message. The agent can emit citations directly, and an application converter can attach display metadata.

## Use model-emitted citations

A Turnspan server configured with a native Responses agent converts
`file_citation`, `container_file_citation`, and `url_citation` annotations
into ChatKit `Annotation` objects and attaches them to streamed message content.

Provide the model with citable evidence via tools to receive citation annotations, most commonly:

- `FileSearchTool` for uploaded documents (emits `file_citation`)
- `WebSearchTool` for live URLs (emits `url_citation`)

Use the default streaming delivery to forward these annotations. The `reviewed_text` delivery mode publishes the final text without annotations.

### Customize how citations are converted

Sometimes the default rendering for model-emitted citations is not very helpful. For example, file citations may not include enough metadata for ChatKit to show a meaningful default title or description. You can pass a custom [`ResponseStreamConverter`](../api/turnspan/agents.md#turnspan.agents.ResponseStreamConverter) and override:

- `file_citation_to_annotation`
- `container_file_citation_to_annotation`
- `url_citation_to_annotation`

Here is a minimal example that enriches file citations with a more helpful title/description using an internal mapping:

```python
from turnspan.agents import ResponseStreamConverter
from turnspan.models import Annotation, FileSource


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

Install the converter once when constructing the server.

```python
from turnspan.server import Server

server = Server(agent, store=store, stream_converter=converter)
```

You can also return an `EntitySource` instead of a `FileSource` to control the inline label, handle clicks, and customize the popover preview. For more on entity annotations (including `interactive` click/preview hooks), see [Annotating with custom entities](#annotating-with-custom-entities) below.


## Annotating with custom entities

You can attach `EntitySource` items as annotations to show entity references inline in assistant text and in the **Sources** list below the message.

Entity annotations support a few UI-focused fields:

- `icon`: Controls the icon shown for the entity in the default inline/hover UI.
- `label`: Customizes what's shown in the default entity hover header (when you are not rendering a custom preview).
- `inline_label`: Shows a label inline instead of an icon.
- `interactive=True`: Wires the annotation to client-side callbacks (`ChatKitOptions.entities.onClick` and `ChatKitOptions.entities.onRequestPreview`).

```python
from turnspan.agents import ResponseStreamConverter
from turnspan.models import Annotation, EntitySource


class EntityCitations(ResponseStreamConverter):
    async def file_citation_to_annotation(self, citation):
        if citation.file_id != "file_123":
            return await super().file_citation_to_annotation(citation)
        return Annotation(
            source=EntitySource(
                id="product_123",
                title="Product catalog",
                icon="suitcase",
                label="Catalog",
                interactive=True,
                data={"href": "/products/123"},
            ),
            index=citation.index,
        )
```

For annotations with `interactive=True`, use [`entities.onClick`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onclick) for navigation. Return `{ preview: widget }` with a `Basic` widget, or `{ preview: null }`, from [`entities.onRequestPreview`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onrequestpreview). The browser receives the `data` payload, so include only values the user can see.
