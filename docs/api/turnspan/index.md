# Turnspan API reference

Import `Server` from `turnspan` and give it an Agents SDK agent and a
conversation store. The app supplies an authenticated request context for
each call. The base package includes the Agents SDK.
Run `make serve-docs` from this checkout to see the rendered Python
signatures alongside these module guides.
[Server constructor](server.md#construct-a-server)

## Server and transport

| Starting point | Entry point |
| --- | --- |
| A FastAPI route with a raw HTTP request | Call [`process_request`](fastapi.md#request-handlers). It parses the request, returns JSON or a stream, and closes the stream on disconnect. Install the `fastapi` extra. |
| A FastAPI route that checks the requested action before dispatch | Call [`read_request`](fastapi.md#request-handlers) to enforce the body limit, apply your policy, then pass the parsed request to `process_operation`. |
| A custom transport delivering ChatKit requests | Pass a parsed [browser request](requests.md) to [`Server.process`](server.md#operations). Use [`turnspan.protocol`](protocol.md) to encode replies and events. |
| Python code calling the server directly | Pass a typed [operation](operations.md) and the request context to [`Server.execute`](server.md#operations). |
| A correction during an active turn | Enable [live input](../../guides/respond-to-user-message.md#correct-a-running-agent) and call `Server.steer` with the current turn ID. |

A custom transport that receives a [`StreamingResult`](server.md#streaming-results)
owns the iterator. Use it as an async context manager so early exits close
the stream. Its `final_state` reports the persisted outcome when available.
See [custom HTTP delivery](../../guides/http-delivery.md#own-custom-http-delivery),
[stream events](events.md), [SDK errors](errors.md), and
[structured diagnostics](diagnostics.md).

Use `on_diagnostic` for individual failures and `on_request_finished` for the
final request outcome. The [logging and tracing guide](observability.md)
shows how to write JSON logs or attach events to an OpenTelemetry span.

After a disconnect or restart, read [`Server.execution_status`](execution.md).
Use the [recovery guide](../../guides/execution.md) to distinguish a pending
input from an uncertain tool result.

## Storage and models

- [`SQLiteThreadStore`](sqlite.md) provides
  owner-scoped storage for threads, model history, attachment records, callbacks,
  approvals and live input. Install the `sqlite` extra and pass the authenticated
  owner's ID in `context.user_id`.
- A custom [`ThreadStore`](store.md#thread-storage) persists the
  browser transcript, turn state, and private [model exchanges](memory.md).
  [`ClientToolThreadStore`](store.md#browser-tool-callbacks)
  adds browser tool callbacks. [Store checks](store_checks.md) exercise each
  supported contract against your implementation.
- For tool approvals, [`ApprovalThreadStore`](store.md#approval-storage)
  saves the checkpoint and review IDs. After authorizing the reviewer, use
  [`Server.pending_reviews`](server.md#approvals) to describe each call. Pass
  decisions keyed by review ID to [`Server.resume_approval`](server.md#approvals)
  when your endpoint records the decision and opens the stream together.
  If your app records the decision separately, use
  [`Server.approve`](server.md#approvals) and then
  [`Server.continue_approval`](server.md#approvals)
  with the accepted successor's turn ID. [Approval guide](../../guides/tool-approvals.md)
- [`turnspan.models`](models.md) defines threads, items, and attachments.
  [`InputConverter`](agent_input.md) maps
  new user content and form answers to model input. The [model memory guide](../../concepts/model-memory.md)
  explains which previous exchanges the next run receives.
- Use the [upload guide](../../guides/upload-files.md) to choose a file transfer
  strategy. The [attachments API](attachments.md) covers verification, upload
  preparation and binding a file to a message.

## Widgets and actions

- Build a [widget](widgets.md) in Python, load a [`.widget` template](templates.md),
  or supply a [widget JSON tree](widget_models.md). [`turnspan.widget_stream`](widget_stream.md)
  streams widget updates. [`turnspan.icons`](icons.md) lists the supported icon names.
- An agent tool can publish a widget through [`AgentContext.stream_widget`](agents.md#agent-context)
  or send transient progress and client effects through [`AgentContext.emit`](agents.md#agent-context).
  Reviewed text delivery withholds these intermediate events.
- [Action configuration](actions.md) connects a widget interaction to an
  app handler. A streaming handler receives a [`Turn`](turns.md)
  with the request context and a [`WidgetActionTurn`](turns.md).
  An async generator yields UI results such as `TextReply`, `ShowWidget`,
  `ReplaceWidget` or `ShowForm`. To transfer control to the agent, write
  an async function that returns `RunAgent`. An `async def` handler in
  `sync_actions` returns a single
  result, either `ReplaceWidget`, `PreviewWidget` or `None`.
  [Widget actions](../../concepts/actions.md#widget-actions)
