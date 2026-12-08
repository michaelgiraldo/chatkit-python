# Turnspan API Reference

## Server and transport

- [`ChatKitServer`](server.md#chatkit.server.ChatKitServer) handles parsed
  operations and calls `respond(turn)` for streaming turns.
  [`StreamingResult`](server.md#chatkit.server.StreamingResult) owns the event
  iterator and exposes `final_state` after finalization.
- [`chatkit.turns`](turns.md) defines typed inputs, including
  [`WidgetActionTurn`](turns.md#chatkit.turns.WidgetActionTurn), and turn
  outcomes. The `Turn` carries your app's request context.
- [`chatkit.fastapi`](fastapi.md) parses requests, prepares HTTP responses,
  and closes streams on disconnect. Install the `fastapi` extra to use it.
  After applying app request policy to a parsed operation, call
  [`process_operation`](fastapi.md#chatkit.fastapi.process_operation). For
  custom delivery, call `server.process` and manage the result in your route.
  [Custom HTTP delivery](../../guides/prepare-your-app-for-production.md#own-custom-http-delivery)
- [`chatkit.protocol`](protocol.md) parses JSON requests and encodes JSON and
  SSE for transports. See the [request models](requests.md),
  [stream events](events.md), and [SDK errors](errors.md) for details.

## Storage and models

- [`ThreadStore`](store.md#chatkit.store.ThreadStore) persists threads, items,
  and turn state. [`ClientToolThreadStore`](store.md#chatkit.store.ClientToolThreadStore)
  adds browser tool callbacks. [Store checks](store_checks.md) verify the
  contract against your app's store.
- [`AttachmentStores`](store.md#chatkit.store.AttachmentStores) groups the
  adapters for attachment files and metadata.
  [`TwoPhaseAttachmentStore`](store.md#chatkit.store.TwoPhaseAttachmentStore)
  adds upload preparation for browsers that call `attachments.create`.
- [`chatkit.models`](models.md) defines threads, items, and attachments.
  [`chatkit.agent_input`](agent_input.md) converts stored history into model
  input, and [`chatkit.agents`](agents.md) adapts streamed Agents SDK output.

## Widgets and actions

- [`chatkit.widgets`](widgets.md) provides typed builders.
  [`chatkit.widget_models`](widget_models.md) represents widget JSON trees,
  [`chatkit.widget_stream`](widget_stream.md) streams widget updates, and
  [`chatkit.templates`](templates.md) loads exported `.widget` files.
- [`chatkit.actions`](actions.md) defines outgoing action configuration and
  [`IncomingAction`](actions.md#chatkit.actions.IncomingAction), the browser
  action received by the server. [`chatkit.icons`](icons.md) defines the
  icon names used in widgets and progress events.
