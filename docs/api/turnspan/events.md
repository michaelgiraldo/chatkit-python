# Stream events

## Thread events

`ThreadStreamEvent` describes updates Turnspan sends to the browser. Thread
events introduce or update conversation metadata. Item events add, update,
complete, replace, or remove an entry in the transcript. A completed
item can precede the [end of the turn](../../concepts/thread-stream-events.md#closing-a-stream).

## Progress and client effects

Use a `ProgressUpdateEvent` for a temporary progress indicator or a
`ClientEffectEvent` to ask the browser app to act on JSON data.
`StreamOptionsEvent` conveys options such as whether a visitor can stop a
stream.

## Stream errors

An `ErrorEvent` conveys a failure to the browser. Built-in recovery messages
disable retry because an action may already have taken effect. The event
does not establish whether the store saved the reply.
[Check the outcome](../../guides/troubleshoot.md#decide-whether-to-repeat-an-action)
before offering an application-level retry.

::: turnspan.events
