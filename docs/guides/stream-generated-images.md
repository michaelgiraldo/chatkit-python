# Stream generated images

Stream generated images to the client while your agent is running, and persist them in a storage-friendly format.

This guide covers:

- Adding an image generation tool to your agent
- Converting streamed base64 images into URLs so your datastore does not store raw base64 strings
- Converting generated image thread items to model input for continued conversation
- Streaming partial images (progressive previews)

## Add an image generation tool to your agent

To let the model generate images, add the Agents SDK image generation tool to your agent's tool list.

```python
from agents import Agent
from agents.tool import ImageGenerationTool


agent = Agent(
    name="designer",
    instructions="Generate images when asked.",
    tools=[
        ImageGenerationTool(
            tool_config={"type": "image_generation", "output_format": "png"}
        )
    ],
)
```

With the default streaming delivery, `stream_agent_response` adds a
`GeneratedImageItem` when an image generation call starts. It streams partial
previews as they arrive and finalizes the item when the result arrives.

## Avoid storing raw base64 in your datastore

By default, `ResponseStreamConverter.base64_image_to_url` creates a PNG data
URL. The examples select PNG to match that behavior. If you choose a different
output format, have your converter use the matching MIME type.

That's convenient for demos, but it can bloat your persisted thread items. In production, you'll usually want to:

- Store the bytes privately under a stable object key and retain a reference
  to that key from the generated image ID.
- Use a stable application URL in the `GeneratedImageItem` that checks access
  before serving the image. If you deliver signed storage URLs directly, mint
  a fresh one before returning the image to an authorized browser, including
  on history reload.

Keep the stable object reference for the lifetime of the thread. A signed URL
issued during generation can expire while the thread is still available.

### Override `ResponseStreamConverter.base64_image_to_url`

Subclass `ResponseStreamConverter` and override `base64_image_to_url`. This method is called for both:

- Final images
- Partial images (when `partial_images` streaming is enabled)

```python
import base64

from chatkit.agents import ResponseStreamConverter


class MyResponseStreamConverter(ResponseStreamConverter):
    async def base64_image_to_url(
        self,
        image_id: str,
        base64_image: str,
        partial_image_index: int | None = None,
    ) -> str:
        # `image_id` stays the same for the whole generation call (including partial updates).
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

### Pass your converter to `stream_agent_response`

Inside `respond`, build `input_items` from your thread history as shown in
[Respond to a user message](respond-to-user-message.md#load-thread-history-recommended-default).
Pass your converter into `stream_agent_response` to persist the returned URL
on the `GeneratedImageItem`.

```python
from contextlib import aclosing

from agents import Runner

from chatkit.agents import AgentContext, stream_agent_response

agent_context = AgentContext(
    thread=turn.thread, store=self.store, request_context=turn.context, resume_from=None
)
result = Runner.run_streamed(agent, input_items, context=agent_context)

async with aclosing(
    stream_agent_response(agent_context, result, converter=MyResponseStreamConverter())
) as events:
    async for event in events:
        yield event
```

## Convert generated image thread items to model input

On later turns, you'll often feed prior thread items (including generated images) back into the model as context.

By default, `ThreadItemConverter.generated_image_to_input` sends the generated image back to the model as:

- A short text preface
- An `input_image` content part with `image_url=item.image.url`

If `item.image.url` is not publicly reachable by the model runtime (for example, it's a private intranet URL, or a localhost URL, or requires cookies), image understanding and image-to-image flows may fail.

Resolve the original object through its stable reference. For each model run:

- Convert the stored image back into a base64 `data:` URL when building model input
- Generate a fresh signed URL valid for the duration of the run

### Override `ThreadItemConverter.generated_image_to_input`

Override `generated_image_to_input` and replace `image_url` with something the image API can fetch.

```python
import base64

from openai.types.responses import ResponseInputImageParam, ResponseInputTextParam
from openai.types.responses.response_input_item_param import Message

from chatkit.agent_input import ThreadItemConverter
from chatkit.models import GeneratedImageItem


class MyThreadItemConverter(ThreadItemConverter):
    def __init__(self, context: RequestContext):
        self.context = context

    async def generated_image_to_input(self, item: GeneratedImageItem):
        if not item.image:
            return None

        # Option A: rehydrate to a data URL (works when you can fetch bytes yourself).
        # Replace `download_blob(...)` with your app's storage call to fetch the image bytes.
        image_bytes = await download_blob(item.image.id, self.context)
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        image_url = f"data:image/png;base64,{b64}"

        return Message(
            type="message",
            role="user",
            content=[
                ResponseInputTextParam(
                    type="input_text",
                    text="The following image was generated by the agent.",
                ),
                ResponseInputImageParam(
                    type="input_image",
                    detail="auto",
                    image_url=image_url,
                ),
            ],
        )
```

When building your model input, use your custom converter instead of `simple_to_agent_input`:

```python
input_items = await MyThreadItemConverter(turn.context).to_agent_input(items)
```

## Stream partial images (progressive previews)

You can stream partial images so users see progressive previews as the image is being generated.

### Enable partial images in the tool config

Set `partial_images` in the tool config:

```python
from agents.tool import ImageGenerationTool

image_tool = ImageGenerationTool(
    tool_config={
        "type": "image_generation",
        "output_format": "png",
        "partial_images": 3,
    },
)
```

### Show progress for partial images

Pass the same `partial_images` value to `ResponseStreamConverter` (or your subclass). ChatKit uses it to compute a `progress` value (between 0 and 1) for each partial image update.

Use the forwarding block below inside `respond`, with a converter such as
`MyResponseStreamConverter(partial_images=3)`. The `aclosing` block closes the
model stream when the user presses Stop or the client disconnects.

<!-- fmt: off -->

```python
--8<-- "docs/examples/stream_image_previews.py"
```

<!-- fmt: on -->

During the run, ChatKit will emit:

- `ThreadItemAddedEvent` for the initial `GeneratedImageItem`
- `ThreadItemUpdatedEvent` with `GeneratedImageUpdated(image=..., progress=...)` for each partial image
- `ThreadItemDoneEvent` when the final image arrives
