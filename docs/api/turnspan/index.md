# Turnspan API Reference

## Server and transport

- [`Server`](server.md#turnspan.server.Server) takes a native agent and a conversation store.
  Call `execute(operation, context)` with a [typed operation](operations.md).
  [`StreamingResult`](server.md#turnspan.server.StreamingResult) owns the
  event iterator and exposes its final state.
- [`turnspan.turns`](turns.md) defines typed inputs, including
  [`WidgetActionTurn`](turns.md#turnspan.turns.WidgetActionTurn), and streaming widget action outcomes. The `Turn` carries your app's request context. An action can yield
  [`TextReply`](turns.md#turnspan.turns.TextReply),
  [`ShowWidget`](turns.md#turnspan.turns.ShowWidget), and
  [`ReplaceWidget`](turns.md#turnspan.turns.ReplaceWidget) for the server to
  allocate item IDs and persist changes. Yield `ShowForm(inputs)` to collect a structured answer or `RunAgent(text)` to start one native run.
- [`turnspan.fastapi`](fastapi.md) parses requests, prepares HTTP responses,
  and closes streams on disconnect. Install the `fastapi` extra to use it.
  After applying app request policy to a parsed browser request, call
  [`process_operation`](fastapi.md#turnspan.fastapi.process_operation). For
  custom delivery, call `server.process(parsed_request, context)` and manage the result in your route.
  [Custom HTTP delivery](../../guides/prepare-your-app-for-production.md#own-custom-http-delivery)
- [`turnspan.protocol`](protocol.md) parses JSON requests and encodes JSON and
  SSE for transports. It translates [browser requests](requests.md) to
  [conversation operations](operations.md). See the [stream events](events.md)
  and [SDK errors](errors.md) for details.

[`AgentContext.emit`](agents.md#turnspan.agents.AgentContext.emit) lets a function tool send transient progress or a client effect during streaming delivery. Use `context.stream_widget` or the workflow methods to publish display items. The server projects assistant messages from the native SDK run. Reviewed text delivery withholds intermediate UI events.

## Storage and models

- [`ThreadStore`](store.md#turnspan.store.ThreadStore) persists threads, items,
  and turn state. [`ClientToolThreadStore`](store.md#turnspan.store.ClientToolThreadStore)
  adds browser tool callbacks. [`ApprovalThreadStore`](store.md#turnspan.store.ApprovalThreadStore)
  saves checkpoint-scoped review IDs and resumes the matching turn. [Store checks](store_checks.md)
  verify the contract against your app's store.
- [`SQLiteThreadStore`](sqlite.md#turnspan.sqlite.SQLiteThreadStore) implements
  conversation storage, attachment records, browser callbacks, and reviewed
  approvals. Install the `sqlite` extra to use it.
- [`AttachmentService`](attachments.md#turnspan.attachments.AttachmentService)
  coordinates upload preparation and file verification. An
  [`AttachmentRecordStore`](attachments.md#turnspan.attachments.AttachmentRecordStore)
  keeps records with the conversation store so message admission and attachment
  binding share a transaction.
- [`turnspan.models`](models.md) defines threads, items, and attachments.
  [`turnspan.agent_input`](agent_input.md) converts new user content and form submissions for the agent.
- [Model memory](../../concepts/model-memory.md) explains how the runtime selects
  a parent exchange, replays native tool results and resumes approvals.

## Widgets and actions

- [`turnspan.widgets`](widgets.md) provides typed builders.
  [`turnspan.widget_models`](widget_models.md) represents widget JSON trees,
  [`turnspan.widget_stream`](widget_stream.md) streams widget updates, and
  [`turnspan.templates`](templates.md) loads exported `.widget` files.
- [`turnspan.actions`](actions.md) defines outgoing action configuration and
  [`IncomingAction`](actions.md#turnspan.actions.IncomingAction), the browser
  action received by the server. [`turnspan.icons`](icons.md) defines the
  icon names used in widgets and progress events.
