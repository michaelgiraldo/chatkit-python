# Stream generated images

Use streaming delivery to show a generated image as the agent runs.
For production, [store the image privately](#avoid-storing-raw-base64-in-browser-items)
and keep a stable display URL in the transcript. To show previews as the image
renders, [enable partial images](#stream-partial-images-progressive-previews).

## Add an image generation tool to your agent

Add the Agents SDK image generation tool to the agent's tool list. The agent
uses a text model and the tool selects its own image model. This example uses
`gpt-image-2.6-flare` in the [Responses image generation tool](https://developers.openai.com/api/reference/resources/responses/methods/create).

```python
from agents import Agent
from agents.tool import ImageGenerationTool


agent = Agent(
    name="designer",
    instructions="Generate images when asked.",
    model="gpt-6.2-sol",
    tools=[
        ImageGenerationTool(
            tool_config={
                "type": "image_generation",
                "model": "gpt-image-2.6-flare",
                "output_format": "png",
            }
        )
    ],
)
```

With the default streaming delivery, Turnspan adds a
`GeneratedImageItem` when an image generation call starts. It streams partial
previews as they arrive and finalizes the item when the result arrives.

A finished image can still belong to an unfinished response. If a
[live correction](respond-to-user-message.md#correct-a-running-agent)
replaces that response, Turnspan removes its previews and finished images
from the transcript. Your app remains responsible for deleting any files
the converter wrote to external storage.

## Avoid storing raw base64 in browser items

By default, `ResponseStreamConverter.base64_image_to_url` creates a PNG data
URL. The examples select PNG to match that behavior. If you choose a different
output format, have your converter use the matching MIME type.

A data URL stores the image bytes in every copy of the item. For production,
keep the bytes separate from the displayed URL.

- Store the bytes privately under a stable object key and retain a reference
  to that key from the generated image ID.
- Use a stable application URL in the `GeneratedImageItem` that checks access
  before serving the image. If you deliver signed storage URLs directly, mint
  a fresh one before returning the image to an authorized browser, including
  on history reload.

Keep the stable object reference for the lifetime of the thread. A signed URL
issued during generation can expire while the thread is still available.

### Override `ResponseStreamConverter.base64_image_to_url`

Turnspan calls this method for every preview and the final image. Give
preview objects a short retention period so they expire even if the visitor
stops generation before the final image arrives.

```python
import base64

from turnspan.agents import ResponseStreamConverter


class MyResponseStreamConverter(ResponseStreamConverter):
    async def base64_image_to_url(
        self,
        image_id: str,
        base64_image: str,
        partial_image_index: int | None = None,
    ) -> str:
        # Turnspan allocates one image ID for all previews and the final image.
        # Use `partial_image_index` to derive distinct blob IDs for each partial image.
        blob_id = (
            image_id
            if partial_image_index is None
            else f"{image_id}-partial-{partial_image_index}"
        )
        # Replace `upload_blob(...)` with your app's storage call (S3, GCS, filesystem, etc).
        # It should return a URL that your client can load later.
        url = await upload_blob(
            blob_id,
            base64.b64decode(base64_image),
            "image/png",
        )
        return url
```

### Configure the server

Pass the converter to `Server` to persist the returned URL on the visible
`GeneratedImageItem`.

```python
from turnspan.server import Server

server = Server(agent, store=store, stream_converter=MyResponseStreamConverter())
```

## Continue an image conversation

Turnspan continues the agent with private native model history. The saved
ChatKit image supplies the browser with its display URL on reload. An
application that lets users submit an existing image as new input should
authorize access to the image and supply bytes or a URL the model can read.
The browser converter controls the displayed image and its URL. The SDK’s
native exchange can still contain image data. Account for those bytes when
setting private-history retention and context budgets.

## Stream partial images (progressive previews)

You can stream partial images so users see progressive previews as the image is being generated.

### Enable partial images in the tool config

Replace the image tool in the agent's `tools` list with this configuration.
Use the same model and output format as the initial example.

```python
from agents.tool import ImageGenerationTool

image_tool = ImageGenerationTool(
    tool_config={
        "type": "image_generation",
        "model": "gpt-image-2.6-flare",
        "output_format": "png",
        "partial_images": 3,
    },
)
```

### Show progress for partial images

Pass the same `partial_images` value to the converter. Turnspan uses it to
calculate `progress` between 0 and 1 for each preview. The example below
uses the default PNG data URLs. If you store images privately, use
`MyResponseStreamConverter(partial_images=3)` in its place.

The [image server example](../examples/stream_image_previews.py) configures
the converter when constructing the server. Turnspan closes the
model stream if a visitor presses Stop or disconnects.

<!-- fmt: off -->

```python
--8<-- "docs/examples/stream_image_previews.py"
```

<!-- fmt: on -->

During the run, Turnspan sends the following events to ChatKit.

- `ThreadItemAddedEvent` for the initial `GeneratedImageItem`
- `ThreadItemUpdatedEvent` with `GeneratedImageUpdated(image=..., progress=...)` for each partial image
- `ThreadItemDoneEvent` when the final image arrives
