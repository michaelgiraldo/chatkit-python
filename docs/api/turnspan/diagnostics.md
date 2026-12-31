# Diagnostics

Use two synchronous callbacks on [`Server`](server.md) to observe a request.
Both receive immutable records. Either callback can be used on its own.

| Callback | Record | When it runs |
| --- | --- | --- |
| `on_diagnostic` | `Diagnostic` (`operation.failed`) | Once per reported failure. Several failures can occur during the same request. |
| `on_request_finished` | `RequestOutcome` (`request.finished`) | Once when the outer request finishes, including a rejection, cancellation or disconnect. Consume or close a Python stream to finish the request. |

An expected rejection can finish without a failure record. A diagnostic can
also describe a problem that leaves the request successful, such as a failed
observer after the reply was saved. For application work after a running
turn settles, use the separate async [`on_turn_finished` hook](../../guides/respond-to-user-message.md#observe-the-turn-outcome).

## Read a record

Call `record.to_dict()` for JSON-compatible values. The same values appear
as `turnspan_` fields on Python log records, such as `turnspan_stage` and
`turnspan_exception_type`. The `turnspan_event` attribute holds the record
itself. The [JSON formatter](observability.md) uses unprefixed field names.

| Shared field | Meaning |
| --- | --- |
| `schema_version`, `event` | Version `2` and the record type. Use both when decoding. |
| `request_id` | One server-generated reference for the request. A diagnostic outside a request can lack this value. |
| `operation` | Outer operation such as `thread.create` or `attachment.delete`. A request that fails before dispatch can have `request`. |
| `turn_id` | Turn identifier when known. A proposed ID during admission can exist even if the store never accepted the turn. |
| `execution_id`, `revision` | One [goal](../../guides/execution.md#find-the-right-attempt) and the attempt’s position within it, starting at zero. Both can be `None` when this request did not start an attempt. |
| `state` | Store-confirmed state at that point, or `None` when unavailable. |
| `outcome` | What Turnspan could establish at that point. An unconfirmed write can later prove successful. |
| `elapsed_ms` | Monotonic milliseconds since the request began, when available. |
| `failure_id` | Identifies one failure. On a completion record it points to the terminal failure, if any. |

| Failure field | Meaning |
| --- | --- |
| `parent_failure_id` | Links a secondary problem, such as failed cleanup, to the originating failure when available. |
| `stage` | Specific step, such as `finalize_deletion` within `attachment.delete`. |
| `code`, `exception_type` | Machine-readable [failure category](errors.md) and exception class name. Exception text and tracebacks stay out of these fields. |
| `severity` | `warning` or `error`. |
| `recovery` | Recommended next step. See [how to investigate](../../guides/troubleshoot.md#investigate-by-operation). |
| `retry_safe` | Always `False`. An app can separately authorize a visitor retry through a [public error](errors.md#choose-what-visitors-can-see). |

For a failed agent stream, use `stage` alongside `exception_type`. A
`TimeoutError` from the model can report `agent_model`. If an input check
calls a model and that call times out, the outer run reports
`agent_input_guardrail`. The same rule applies to `agent_output_guardrail`.
These failed checks use `agent.execution_failed`. A check that deliberately
rejects the run uses `agent_guardrail` with `agent.guardrail_rejected`.
When the source is unclear, Turnspan keeps `run_agent`. For example, an
app hook can raise `ModelTimeoutError` before a model request is sent.
Use the stage to group failures and the exception type to investigate them.

## Interpret completion

`RequestOutcome` records `http_status` and `delivery`. A direct Python call has
no HTTP status. The FastAPI adapter records the prepared JSON status or
the stream status once headers have been sent. An HTTP 200 stream can
carry an error.

| Delivery | What Turnspan observed |
| --- | --- |
| `returned` | The Python call returned or its stream reached the end. |
| `prepared` | The adapter prepared a non-streaming response for the HTTP server. |
| `sent` | The adapter completed the stream send. Only the client can confirm what it displayed. |
| `disconnected`, `cancelled`, `failed` | Delivery ended early. Check `state` before repeating any work. |

A diagnostic can show `running` before settlement records `failed`. A
disconnect can leave a `completed` turn. Read `state` alongside `outcome`
and `delivery`, then verify external tool receipts separately.

For a stalled [HTTP stream write](../../guides/http-delivery.md#bound-stalled-stream-writes),
look for `stage=chatkit-http-send` and `exception_type=TimeoutError`. The
completion reports `delivery=failed`. A timeout on the final empty body
can leave `state=completed` and `outcome=succeeded`. Reload the thread
before considering another request.

`model_responses`, `input_tokens` and `output_tokens` count responses and
token usage reported by the Agents SDK's `on_llm_end` hook during this
request. A resumed approval counts only new calls. A tool loop can produce
several responses. Missing usage contributes zero. Partial calls, HTTP
retries and independent clients inside tools may go unobserved. Use these
counts to investigate changes in work per turn. Use provider reports for
billing. The counters contain no message or tool content.

`reused_tool_call_id_count` counts distinct IDs that appear in a new
`function_call` after a matching call and output in the local input to
the Agents SDK. Three successive call and output pairs sharing an ID count
as one. The count includes no tool names, IDs, arguments or results.

- **Positive** — [check the provider's call IDs](../../concepts/model-memory.md#keep-tool-results-distinct).
  Replaying a whole pair can also trigger the count. A corrected output
  alone does not. The count cannot establish data loss or justify a retry.
- **Zero** — Turnspan saw no such sequence. Calls before the first output,
  history outside the replay window, provider-managed history and restored
  approval state are outside this check.

Use `current_request_id()` inside a callback, `StreamingResult.request_id`
from Python or the FastAPI response's `X-Request-ID` header. A repeated
approval can have a new request ID and the same successor turn ID.

[Investigate a failed turn](../../guides/troubleshoot.md) ·
[Connect an application observer](../../guides/troubleshoot.md#connect-an-application-observer) ·
[Configure logging and tracing](observability.md)

::: turnspan.diagnostics
