# Thread stream events

[`ThreadStreamEvent`](../api/turnspan/events.md#thread-events)
objects describe updates during a streaming turn. The HTTP adapter encodes
them as Server-Sent Events (SSE) for the browser.

## Thread metadata updates

Turnspan sends `ThreadCreatedEvent` for a new thread. To save a change
such as a title or status during a streaming action, call
`await server.update_thread(turn, patch)` and yield the returned
`ThreadUpdatedEvent`.

## Thread item events

The server tracks pending items in memory. A visitor can see text before
the server saves the message.

| Event | What the browser learns |
| --- | --- |
| `ThreadItemAddedEvent` | A new item has started streaming. |
| `ThreadItemUpdatedEvent` | A pending item changed, for example when text arrived. |
| `ThreadItemDoneEvent` | This item has been saved. The turn may still be running. |
| `ThreadItemRemovedEvent` | Remove the item by ID, including a pending item withdrawn after review. |
| `ThreadItemReplacedEvent` | Replace an item with the saved revision. |

See the [event types](../api/turnspan/events.md#thread-events) for the
payloads. Read [the turn state](../api/turnspan/turns.md) separately to
decide whether work is complete.

## Errors

For a failure during a turn, Turnspan can send an [`ErrorEvent`](../api/turnspan/events.md#stream-errors)
while the connection is writable. A disconnect or encoding failure can end
the response before the browser receives an error. Use the turn ID and the
[`turnspan` log](../guides/prepare-your-app-for-production.md#monitor-your-chatkit-endpoint)
to investigate. A request reference can identify a failure even before a turn exists.
[Check the stored outcome](../guides/troubleshoot.md) before repeating an
action. Built-in recovery messages disable retry. A saved reply can still
exist after an error event.

A custom Python transport should keep handling exceptions from the iterator.
A failure while settling a turn can raise after an error event. The FastAPI
adapter avoids sending a second error for that failure.

In a streaming widget action, raise [`CustomStreamError`](../api/turnspan/errors.md)
with a message suitable for the visitor. Set `allow_retry=True` when repeating
the action is safe.

## Progress updates

Send `ProgressUpdateEvent` to [show temporary status](../guides/update-client-during-response.md#show-progress-while-tools-run)
while a tool runs.

## Client effects

Send `ClientEffectEvent` to [trigger an action in the browser](../guides/update-client-during-response.md#trigger-client-side-effects-without-blocking),
such as opening a dialog. Use a [client tool](tools.md#client-tools)
when the model needs a result.

## Stream options

Turnspan sends `StreamOptionsEvent` before agent output or a streaming
widget action. Thread creation and the saved user message can appear first.
Set `allow_cancel=False` on the server to disable the browser stop control.
A visitor can still disconnect.

## Closing a stream

Close the ChatKit iterator when the HTTP response exits. A client can disconnect
while the transport is sending an event, between reads from the ChatKit stream.
`StreamingResult` is an async iterator of typed events. For a custom transport,
own it with `async with result` and encode each event with
`turnspan.protocol.encode_sse`. Closing an active stream stops its producer
and, while the turn is still running and current, attempts to save nonempty
partial assistant text. A cancelled [retry](model-memory.md#retry-a-message)
discards its provisional output and preserves the previous answer. Closing during a client tool handoff cancels the
pending call unless the server already accepted its result. A completed
handoff leaves the call pending for the browser.
[Client tool lifecycle](../guides/update-client-during-response.md#know-when-a-callback-can-complete)

If the transport reads from the stream in a separate task, cancel and await
that task before closing the stream. After the iterator ends or closes,
`result.final_state` gives the state returned by the store. A
[duplicate Python send](../guides/respond-to-user-message.md#prevent-duplicate-sends-from-python)
reports the state at lookup and emits no events. For a new stream the state
is `None` until finalization. It can stay `None` if no turn was accepted,
the record was deleted or the store could not confirm the outcome. Check the saved state
before retrying an operation that may already have taken effect. An item
completion event can arrive before the turn settles.

For FastAPI or Starlette, use `turnspan.fastapi.process_request`. Its default
streaming response listens for `http.disconnect` while it waits for the next
event, so a visitor can leave even when the producer is silent. On servers
advertising ASGI HTTP spec 2.4 or later, a failed write can also signal that
the connection closed. A [write timeout](../guides/http-delivery.md#bound-stalled-stream-writes)
reports failed delivery even if the peer stays connected. Check the saved
turn before retrying.

[ASGI HTTP specification](https://asgi.readthedocs.io/en/stable/specs/www.html#disconnected-client-send-exception)
· [FastAPI adapter reference](../api/turnspan/fastapi.md)

Turnspan closes the agent stream on cancellation. If your streaming widget
action forwards an async generator, wrap it in `contextlib.aclosing` so
closing the action also releases its producer.

## Browser message identity

Turnspan allocates the browser item ID when a model message first appears.
Deltas, citations, completion, and reloaded history use that same ID. A model
may reuse an item ID on another run or output. Turnspan gives each new
message a fresh browser ID, including messages delivered after output review.
Use the browser ID to reference an item in ChatKit. The native tool call ID
and Responses continuation ID belong to the private model exchange.

## Related guides

- [Respond to a user message](../guides/respond-to-user-message.md)
