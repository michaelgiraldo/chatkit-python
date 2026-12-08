# Turnspan API Reference

## Server and transport

- [`ChatKitServer`](server.md#chatkit.server.ChatKitServer) handles parsed
  operations and calls the app's responder for streaming turns. Pass
  `responder=` to configure a callback. Use `execute(operation, context)`
  with a [typed operation](operations.md) when calling from Python.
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
  SSE for transports. It translates [browser requests](requests.md) to
  [conversation operations](operations.md). See the [stream events](events.md)
  and [SDK errors](errors.md) for details.

## Storage and models

- [`ThreadStore`](store.md#chatkit.store.ThreadStore) persists threads, items,
  and turn state. [`ClientToolThreadStore`](store.md#chatkit.store.ClientToolThreadStore)
  adds browser tool callbacks. [`ApprovalThreadStore`](store.md#chatkit.store.ApprovalThreadStore)
  supports durable reviews and resuming the matching turn. [Store checks](store_checks.md)
  verify the contract against your app's store.
- [`AttachmentService`](attachments.md#chatkit.attachments.AttachmentService)
  coordinates upload preparation and file verification. An
  [`AttachmentRecordStore`](attachments.md#chatkit.attachments.AttachmentRecordStore)
  keeps records with the conversation store so message admission and attachment
  binding share a transaction.
- [`chatkit.models`](models.md) defines threads, items, and attachments.
  [`chatkit.agent_input`](agent_input.md) converts stored history into model
  input with the `openai` extra. [`chatkit.agents`](agents.md) adapts streamed
  Agents SDK output with the `agents` extra.

## Widgets and actions

- [`chatkit.widgets`](widgets.md) provides typed builders.
  [`chatkit.widget_models`](widget_models.md) represents widget JSON trees,
  [`chatkit.widget_stream`](widget_stream.md) streams widget updates, and
  [`chatkit.templates`](templates.md) loads exported `.widget` files.
- [`chatkit.actions`](actions.md) defines outgoing action configuration and
  [`IncomingAction`](actions.md#chatkit.actions.IncomingAction), the browser
  action received by the server. [`chatkit.icons`](icons.md) defines the
  icon names used in widgets and progress events.
