# Stream events

## Thread events

`ThreadStreamEvent` describes updates Turnspan sends to the browser. Thread
events introduce or update conversation metadata. Item events add, update,
complete, replace, or remove an entry in the transcript.

## Progress and client effects

Use a `ProgressUpdateEvent` for a temporary progress indicator or a
`ClientEffectEvent` to ask the browser app to act on JSON data.
`StreamOptionsEvent` conveys options such as whether a visitor can stop a
stream.

## Stream errors

An `ErrorEvent` conveys a failure to the browser and can mark the operation
as eligible for retry. For the persisted outcome and operator diagnostics,
see [monitor logs and errors](../../guides/prepare-your-app-for-production.md#monitor-logs-and-errors).

::: turnspan.events
