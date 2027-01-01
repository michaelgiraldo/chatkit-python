# Turnspan server

<a id="server"></a>

## Construct a server

Construct `Server(agent, store=store)` to handle requests from the ChatKit
web component. Supply the authenticated context on each call. The
[server integration guide](../../guides/respond-to-user-message.md) shows
the full route setup.

Use the synchronous [diagnostic callbacks](diagnostics.md) to observe each
failure (`on_diagnostic`) and the final request outcome (`on_request_finished`).
Use the async `on_turn_finished` hook for work that requires a settled turn.
A request can fail before there is a turn, and a turn can report multiple failures.

## Operations

Use `Server.process` with a [parsed ChatKit request](protocol.md) at the
transport boundary. Use `Server.execute` with a typed operation when
calling from Python. Either method can return an immediate reply or a
`StreamingResult`. An accepted turn starts running on the first stream read.
Use an [operation key](../../guides/respond-to-user-message.md#prevent-duplicate-sends-from-python)
to deduplicate Python sends. A result with `replayed=True` is a read-only
receipt. Its `final_state` describes the original turn at lookup time.

To [correct a running agent](../../guides/respond-to-user-message.md#correct-a-running-agent),
enable `live_input=True` and call `Server.steer` with the active thread and
turn IDs. The returned message ID confirms the queue write. The agent
can finish before reading it.

## Inspect and recover work

Read `Server.execution_status` for the authenticated caller. Restrict
`Server.interrupt_execution` and `Server.resolve_effect` to authorized
recovery code. The [recovery guide](../../guides/execution.md) explains
how to verify a lost worker and record external results.

## Approvals

Authorize the reviewer in your application. Call `Server.pending_reviews`
with a [formatter](../../guides/tool-approvals.md#show-safe-summaries)
that converts each private `ToolReview` to safe display text. The result maps
review IDs to summaries. Use those keys with `Server.resume_approval`
to record their decisions and open the continuation stream. If your app records
the decision and opens the stream separately, call `Server.approve` first and
pass the accepted turn ID to `Server.continue_approval`.

## Streaming results

Use a `StreamingResult` as an async context manager when your code owns
delivery. Exiting the context closes the stream. Use `request_id` to find
the corresponding diagnostics. Read `final_state` to learn
what state the store confirmed when the stream ended. It can be `None` if
storage could not confirm the turn’s outcome.

::: turnspan.server
