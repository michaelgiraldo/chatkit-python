# Add annotations in assistant messages

Use annotations to surface a source alongside assistant text. Turnspan
converts citations during streaming. ChatKit displays them inline and in
the message's **Sources** list.

## Use model-emitted citations

A Turnspan server configured with a native Responses agent converts
`file_citation`, `container_file_citation`, and `url_citation` annotations
into ChatKit `Annotation` objects and attaches them to streamed message content.

Connect a tool that supplies sources the model can cite.

- `FileSearchTool` for uploaded documents (emits `file_citation`)
- `WebSearchTool` for live URLs (emits `url_citation`)

Use the default streaming delivery to forward these annotations. The
`reviewed_text` delivery mode publishes the final text without annotations.

### Customize how citations are converted

To add display metadata, subclass
[`ResponseStreamConverter`](../api/turnspan/agents.md#response-conversion)
and override the method for each citation type you need.

- `file_citation_to_annotation`
- `container_file_citation_to_annotation`
- `url_citation_to_annotation`

This example adds a title and description from an app-owned file lookup.
Use metadata suitable for every caller who shares this converter.

```python
from turnspan.agents import ResponseStreamConverter
from turnspan.models import Annotation, FileSource


class MyResponseStreamConverter(ResponseStreamConverter):
    def __init__(self, file_lookup: dict[str, dict[str, str]]):
        super().__init__()
        self._file_lookup = file_lookup

    async def file_citation_to_annotation(self, file_citation) -> Annotation | None:
        info = self._file_lookup.get(file_citation.file_id, {})
        filename = info.get("filename") or file_citation.filename
        if not filename:
            return None

        return Annotation(
            source=FileSource(
                filename=filename,
                title=info.get("title") or filename,
                description=info.get("description"),
            ),
            index=file_citation.index,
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

## Annotating with custom entities

Return an annotation with an `EntitySource` to link a citation to an object
in your app. Install `EntityCitations()` as the server's `stream_converter`
to use the example below.

| Field | What it controls |
| --- | --- |
| `icon` | The default inline and hover icon |
| `label` | The default hover header |
| `inline_label` | Text in place of the inline icon |
| `interactive=True` | Click and preview callbacks |

```python
from turnspan.agents import ResponseStreamConverter
from turnspan.models import Annotation, EntitySource


class EntityCitations(ResponseStreamConverter):
    async def file_citation_to_annotation(self, file_citation):
        if file_citation.file_id != "file_123":
            return await super().file_citation_to_annotation(file_citation)
        return Annotation(
            source=EntitySource(
                id="product_123",
                title="Product catalog",
                icon="suitcase",
                label="Catalog",
                interactive=True,
                data={"href": "/products/123"},
            ),
            index=file_citation.index,
        )
```

For annotations with `interactive=True`, use [`entities.onClick`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onclick) for navigation. Return `{ preview: widget }` with a `Basic` widget, or `{ preview: null }`, from [`entities.onRequestPreview`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/entitiesoption/#onrequestpreview). The browser receives the `data` payload, so include only values the user can see.
