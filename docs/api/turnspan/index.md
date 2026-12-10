# Turnspan API reference

Import `Server` from `turnspan` and give it an Agents SDK agent and a
conversation store. The app supplies an authenticated request context for
each call. Turnspan 15 includes the Agents SDK in the base package.
[Server constructor](server.md#turnspan.server.Server)

## Server and transport

| Starting point | Entry point |
| --- | --- |
| A FastAPI route with a raw HTTP request | Call [`process_request`](fastapi.md#turnspan.fastapi.process_request). It parses the request, returns JSON or a stream, and closes the stream on disconnect. Install the `fastapi` extra. |
| A FastAPI route that checks the requested action before dispatch | Call [`parse_request`](protocol.md#turnspan.protocol.parse_request), apply your policy, then pass the parsed request to [`process_operation`](fastapi.md#turnspan.fastapi.process_operation). |
| A custom transport delivering ChatKit requests | Pass a parsed [browser request](requests.md) to [`Server.process`](server.md#turnspan.server.Server.process). Use [`turnspan.protocol`](protocol.md) to encode replies and events. |
| Python code calling the server directly | Pass a typed [operation](operations.md) and the request context to [`Server.execute`](server.md#turnspan.server.Server.execute). |

A custom transport that receives a [`StreamingResult`](server.md#turnspan.server.StreamingResult)
owns the iterator. Use it as an async context manager so early exits close
the stream. Its `final_state` reports the persisted outcome when available.
See [custom HTTP delivery](../../guides/prepare-your-app-for-production.md#own-custom-http-delivery),
[stream events](events.md), and [SDK errors](errors.md).

## Storage and models

- [`SQLiteThreadStore`](sqlite.md#turnspan.sqlite.SQLiteThreadStore) provides
  owner-scoped storage for threads, model history, attachments, callbacks,
  and approvals. Install the `sqlite` extra and pass the authenticated
  owner's ID in `context.user_id`.
- A custom [`ThreadStore`](store.md#turnspan.store.ThreadStore) persists the
  browser transcript, turn state, and private [model exchanges](memory.md).
  [`ClientToolThreadStore`](store.md#turnspan.store.ClientToolThreadStore)
  adds browser tool callbacks. [Store checks](store_checks.md) exercise each
  supported contract against your implementation.
- For tool approvals, [`ApprovalThreadStore`](store.md#turnspan.store.ApprovalThreadStore)
  saves the checkpoint and review IDs. After authorizing the reviewer, pass
  decisions keyed by those IDs to [`Server.resume_approval`](server.md#turnspan.server.Server.resume_approval)
  when your endpoint records the decision and opens the stream together.
  If your app records the decision separately, use
  [`Server.approve`](server.md#turnspan.server.Server.approve) and then
  [`Server.continue_approval`](server.md#turnspan.server.Server.continue_approval)
  with the accepted successor's turn ID. [Approval guide](../../guides/respond-to-user-message.md#pause-for-tool-approval)
- [`turnspan.models`](models.md) defines threads, items, and attachments.
  [`InputConverter`](agent_input.md#turnspan.agent_input.InputConverter) maps
  new user content and form answers to model input. The [model memory guide](../../concepts/model-memory.md)
  explains which previous exchanges the next run receives.
- The [attachments API](attachments.md) covers file verification, upload
  preparation, and binding an attachment to a message.

## Widgets and actions

- Build a [widget](widgets.md) in Python, load a [`.widget` template](templates.md),
  or supply a [widget JSON tree](widget_models.md). [`turnspan.widget_stream`](widget_stream.md)
  streams widget updates. [`turnspan.icons`](icons.md) lists the supported icon names.
- An agent tool can publish a widget through [`AgentContext.stream_widget`](agents.md#turnspan.agents.AgentContext.stream_widget)
  or send transient progress and client effects through [`AgentContext.emit`](agents.md#turnspan.agents.AgentContext.emit).
  Reviewed text delivery withholds these intermediate events.
- [Action configuration](actions.md) connects a widget interaction to an
  app handler. A streaming handler receives a [`Turn`](turns.md#turnspan.turns.Turn)
  with the request context and a [`WidgetActionTurn`](turns.md#turnspan.turns.WidgetActionTurn).
  It can yield `TextReply`, `ShowWidget`, `ReplaceWidget`, `ShowForm`, or
  `RunAgent`. A synchronous handler returns a saved replacement, a temporary
  preview, or `None`. [Widget actions](../../concepts/actions.md#widget-actions)
