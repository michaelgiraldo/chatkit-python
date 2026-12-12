# Diagnostics

Pass a synchronous `on_diagnostic` callback to `Server` to receive an
immutable `Diagnostic`. The same information is available through Python's
`turnspan` logger. Use `logging.getLogger("turnspan")` to configure it.
Use a structured log formatter to preserve the extra fields. The default log
message shows the operation and exception type.

| Diagnostic | LogRecord | Meaning |
| --- | --- | --- |
| `request_id` | `turnspan_request_id` | Opaque request reference when there is an active server scope. |
| `turn_id` | `turnspan_turn_id` | Turn being processed, when known. |
| `operation` | `turnspan_operation` | Operation or stage that failed, such as `load_model_history`. |
| `code` | `turnspan_code` | Machine-readable [failure category](errors.md). |
| `exception_type` | `turnspan_error_type` | Exception class name. |
| `recovery` | `turnspan_recovery` | Recommended next step, such as `reload` or `verify`. |
| `state` | `turnspan_state` | Store-confirmed state at the time of the diagnostic, when known. |
| `elapsed_ms` | `turnspan_elapsed_ms` | Monotonic milliseconds since request admission began, when available. |

A report can precede settlement. For example, a failed commit attempt can
report `RUNNING` before the store records `FAILED`. Use `on_turn_finished` or
a fresh store read for the durable outcome. Multiple records may share one
request ID. A request ID identifies one attempt. Replaying the same
approval can produce another request ID for the same successor turn.

Expected rejections, cancellation and supersession can complete
without an error diagnostic.

Use `current_request_id()` in an application callback to correlate a record
with your own logs. It returns `None` outside an active request. The adapter
returns the same ID in the `X-Request-ID` header. A direct Python streaming
caller can read `StreamingResult.request_id` after admission.

[Investigate a failed turn](../../guides/troubleshoot.md) ·
[Connect a diagnostic observer](../../guides/troubleshoot.md#connect-an-application-observer)

::: turnspan.diagnostics
