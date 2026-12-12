# Turnspan server

## Server

Construct `Server(agent, store=store)` to handle requests from the ChatKit
web component. Supply the authenticated context on each call. The
[server integration guide](../../guides/respond-to-user-message.md) shows
the full route setup.

## Operations

Use `Server.process` with a parsed ChatKit request at the transport boundary.
Use `Server.execute` with a typed operation when calling from Python.

## Approvals

Authorize the reviewer in your application. Call `Server.pending_reviews`
with a [formatter](../../guides/respond-to-user-message.md#pause-for-tool-approval)
that converts each private `ToolReview` to safe display text. The result maps
review IDs to summaries. Use those keys with `Server.resume_approval`
to record their decisions and open the continuation stream. If your app records
the decision and opens the stream separately, call `Server.approve` first and
pass the accepted turn ID to `Server.continue_approval`.

## Streaming results

Use a `StreamingResult` as an async context manager when your code owns
delivery. Exiting the context closes the stream. Read `final_state` to learn
what state the store confirmed when the stream ended. It can be `None` if
storage could not confirm the turn’s outcome.

::: turnspan.server
