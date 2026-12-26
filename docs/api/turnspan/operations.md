# Typed server operations

Pass a typed operation and the caller's context to `await server.execute(...)`.
For example, `ReadThread` returns a single reply. `AddUserMessage` returns a
[`StreamingResult`](server.md#streaming-results). Consume the stream in an
async context manager and check its `final_state` after closing it. A rejected
message can produce an error event before Turnspan assigns a turn ID.

For `CreateThread`, `AddUserMessage` and `StreamWidgetAction`, the
[`operation_key` argument](../../guides/respond-to-user-message.md#prevent-duplicate-sends-from-python)
belongs to `Server.execute`. A matching send returns a receipt without
stream events. A new send needs its own key.

For incoming ChatKit JSON, use the [browser protocol](protocol.md).

::: turnspan.operations
