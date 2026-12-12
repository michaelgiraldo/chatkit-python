# Thread stream events

[`ThreadStreamEvent`](../api/turnspan/events.md#thread-events)
objects describe updates during a streaming turn. The HTTP adapter encodes
them as Server-Sent Events (SSE) for the browser.

## Thread metadata updates

Turnspan emits a creation event when it saves a new thread. To save metadata changes such as a title or status and show them in the UI, apply a patch with `Server.update_thread` and yield the returned event.

- [`ThreadCreatedEvent`](../api/turnspan/events.md#thread-events): introduce a new thread
- [`ThreadUpdatedEvent`](../api/turnspan/events.md#thread-events): update the current thread metadata such as title or status

## Thread item events

Thread item events update the conversation view. Completion, replacement, and
removal update the store before reaching the browser.

- [`ThreadItemAddedEvent`](../api/turnspan/events.md#thread-events): introduce a new item (message, tool call, workflow, widget, etc).
- [`ThreadItemUpdatedEvent`](../api/turnspan/events.md#thread-events): mutate a pending item (e.g., stream text deltas, workflow task updates).
- [`ThreadItemDoneEvent`](../api/turnspan/events.md#thread-events): mark an item complete and persist it.
- [`ThreadItemRemovedEvent`](../api/turnspan/events.md#thread-events): delete an item by id.
- [`ThreadItemReplacedEvent`](../api/turnspan/events.md#thread-events): swap an item in place.

The server tracks pending items in memory while they stream. On cancellation,
the default handler saves pending assistant messages that contain text.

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

Stream [`ProgressUpdateEvent`](../api/turnspan/events.md#progress-and-client-effects)s to show the user transient status while work is in flight.

See [Show progress while tools run](../guides/update-client-during-response.md#show-progress-while-tools-run) for more info.

## Client effects

Use [`ClientEffectEvent`](../api/turnspan/events.md#progress-and-client-effects) to trigger fire-and-forget behavior on the client such as opening a dialog or pushing updates.

See [Trigger client-side effects without blocking](../guides/update-client-during-response.md#trigger-client-side-effects-without-blocking) for more info.

## Stream options

[`StreamOptionsEvent`](../api/turnspan/events.md#thread-events)
sets the options before native output or a streaming widget action reaches the browser.
Thread creation and the saved user message can appear first. Set `allow_cancel=False` on the server to disable the browser stop control.

## Closing a stream

Close the ChatKit iterator when the HTTP response exits. A client can disconnect
while the transport is sending an event, between reads from the ChatKit stream.
`StreamingResult` is an async iterator of typed events. For a custom transport,
own it with `async with result` and encode each event with
`turnspan.protocol.encode_sse`. Closing an active stream stops its producer
and saves partial assistant replies by default. If the stream closes before
it finishes a client tool handoff, Turnspan cancels the pending call that
the handoff opened if the result has yet to be accepted. A completed handoff leaves the call pending for the browser.
[Client tool lifecycle](../guides/update-client-during-response.md#know-when-a-callback-can-complete)

If the transport reads from the stream in a separate task, cancel and await
that task before closing the stream. After the iterator ends or closes,
`result.final_state` gives the state returned by the store. It is `None` until
finalization and can stay `None` if no turn was accepted, its record was
deleted, or the store could not confirm the outcome. Check the saved state
before retrying an operation that may already have taken effect. An item
completion event can arrive before the turn settles.

For FastAPI or Starlette, use `turnspan.fastapi.process_request`. Its default
streaming response listens for `http.disconnect` while it waits for the next
event, so a visitor can leave even when the producer is silent. On servers
advertising ASGI HTTP spec 2.4 or later, a failed write can also signal that
the connection closed. [ASGI HTTP specification](https://asgi.readthedocs.io/en/stable/specs/www.html#disconnected-client-send-exception)
· [FastAPI adapter reference](../api/turnspan/fastapi.md)

Turnspan closes the agent stream on cancellation. If your own streaming widget action forwards an async generator, wrap that generator in `contextlib.aclosing` so closing the action also releases its producer.

## Browser message identity

Turnspan allocates the browser item ID when a model message first appears.
Deltas, citations, completion, and reloaded history use that same ID. A model
may reuse an item ID on another run or output. Turnspan gives each new
message a fresh browser ID, including messages delivered after output review.
Use the browser ID to reference an item in ChatKit. The native tool call ID
and Responses continuation ID belong to the private model exchange.

## Related guides
- [Respond to a user message](../guides/respond-to-user-message.md)
