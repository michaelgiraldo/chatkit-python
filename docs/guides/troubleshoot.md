# Troubleshoot a failed turn

Start with the **request reference**. If a visitor saw an error after a tool
ran, check what was saved before asking them to repeat the action. A timeout
can happen after a successful write.

## Find the request

1. Ask for the reference in Turnspan's recovery message or the
   `X-Request-ID` response header. The FastAPI adapter generates its own ID,
   including for a malformed request. Keep your proxy's request ID as a
   separate field if you need both.
2. Search for that reference in plain logs, `request_id` in Turnspan JSON
   or `turnspan_request_id` on a Python log record. You can also use
   `StreamingResult.request_id` or
   `current_request_id()` inside a server callback. Use the reference only for
   correlation. Authenticate the caller before reading a thread.
3. Look for `request.finished`. Check the [outcome, delivery and saved
   state](../api/turnspan/diagnostics.md#interpret-completion). If the record
   has a `failure_id`, match it to `operation.failed`. Related failures can
   point back to it through `parent_failure_id`, even when cleanup logged first.
4. Read the operation, stage, code and recovery recommendation. For a turn,
   verify the state with `StreamingResult.final_state` or an authorized store
   read. A proposed turn ID alone cannot prove that a write succeeded.

For example, `operation=attachment.delete` and `stage=finalize_deletion`
mean the file removal call returned and the store could not confirm the
final metadata change. Check the file and its deletion record before
attempting another delete. If the stage was `claim_deletion`, the server
had yet to call the file service.

## Decide whether to repeat an action

Suppose a tool recorded a booking and the server timed out saving the reply.
The same `TimeoutError` permits several outcomes.

| What you verify | Safe next step |
| --- | --- |
| The store reports `COMPLETED` and the reply is visible | Reload the thread. The reply is already saved. |
| The [current attempt](execution.md#choose-the-next-step) is `WAITING` and reports `ANSWER` | Resume its [approval](tool-approvals.md), form or browser tool through the app. |
| A worker disappeared while `RUNNING` | [Verify its status and check external receipts](execution.md#retire-a-lost-worker). |
| The turn failed and the booking service has a receipt | Recover the booking result using that receipt. Repeating the tool could create a second booking. |
| A write cannot be confirmed | Check the database and the external system before sending another request. |
| Your app proves the action is safe to repeat | Offer a retry through your application. |

`allow_retry=False` tells ChatKit to disable visitor retries for that error. It does not set the
OpenAI client's HTTP retry limit (`max_retries`) or the Agents SDK's
model retry policy (`ModelSettings.retry`). Check both when one turn
produces several provider requests.

With OpenAI Python, attach `on_retry` and `on_call_finished` to your
`AsyncOpenAI` client to count HTTP attempts. A retry event describes a
planned wait. The call summary reports actual sends. For example, an HTTP
429 response with a `Retry-After` delay above 120 seconds can end the call
with `stop_reason="retry_delay_exceeded"` before any retry is sent.

The model demo sets `Server(..., rate_limit_retry_budget_seconds=5)`.
The OpenAI client checks HTTP 429 retry waits against a shared deadline
starting when Turnspan launches the SDK run. Later calls within that run
have less time left. Each approval resume or browser continuation starts
a new run. A shorter enclosing OpenAI budget still applies.

Omit the option to inherit the client's policy. Zero disables OpenAI HTTP
429 retries within the run. This setting leaves in-flight sends, other
HTTP errors and the separate Agents SDK retry policy alone. Configure
request timeouts and an overall deadline separately.

For a streaming call, the client can report success before Turnspan reads
the first event. If that read fails, the turn can still fail. Use Turnspan's
[`on_request_finished`](#connect-an-application-observer) for the request
outcome and check the saved turn separately.

Turnspan does not replay tools automatically. A transaction can undo local
writes only. Use an idempotency key or durable receipt for each external
action. A key lets the receiving service recognize a repeated operation.
For hosted tools, [check the client's retry settings](tool-approvals.md#avoid-repeating-a-hosted-tool-request).

## Investigate by operation

The operation tells you what the caller requested. The stage narrows the
investigation to one step. For example, `thread.read` includes separate
`load_thread` and `load_thread_items` reads.

| Stage | What to check |
| --- | --- |
| `prepare_user_message` | Check the application's validation service. The new message has yet to be accepted. |
| `verify_upload` | Verify that the caller owns the upload and that the file store can confirm it is complete. |
| `claim_deletion`, `delete_file`, `finalize_deletion` | Check the deletion claim, file service and final metadata record in that order. |
| `load_operation` | Check access to the store. Keep the [original key and command](respond-to-user-message.md#prevent-duplicate-sends-from-python) when repeating a lookup. |
| `begin_turn`, `begin_retry` | Reload the thread before resubmitting. The message or retry may have been saved even if the store failed to confirm it. |
| `claim_client_tool`, `claim_pending_item` | Look for the accepted result and the next turn before repeating a callback or form submission. |
| `patch_thread`, `replace_widget_if_current` | Reload the thread or widget and compare its state with the requested change. |
| `convert_input` | Check the caller's current access to files and entities. A failed conversion leaves a retry's original answer intact. A new message may already be saved. |
| `load_model_history` | Check the conversation store and the scoped history query. |
| `agent_model`, `agent_tool` | Check model or tool deadlines and external receipts. An uncertain `run_effect` write can stop the run even if the SDK converted a timeout into a tool result. |
| `agent_input_guardrail`, `agent_output_guardrail` | A check failed to finish. Inspect the check and its dependencies. A parallel input check can fail after the model starts. Verify any side effects before retrying. |
| `run_agent` | The SDK could not identify the source. Check callbacks, tools and external receipts before retrying. |
| `validate_policy`, `agent_guardrail` | Check delivery settings and [provider overrides](../migrations/23-to-24.md#move-provider-overrides) on the active agent, including handoff targets. A guardrail tripwire means a check rejected the run, potentially after a tool ran. |
| `normalize_model_exchange` | Check the SDK's history conversion and any required Responses ID. The exchange could not be prepared for persistence. |
| `reserve_effect`, `resolve_effect` | Check the [effect receipt](execution.md#track-external-writes) and the destination. A missing confirmation can follow a successful write. |
| `interrupt_execution` | Reload the attempt. Verify that the worker stopped and that the original attempt still owns the thread before retiring it. |
| `start_turn`, `finish_turn` | Read the turn and verify the current owner. A start or finish failure can leave an accepted or running turn. |
| `commit_model_reply`, `pause_for_approval` | Check the confirmed state and reload the saved reply or pending review when available. If `reconcile_turn` also failed, restore store access and repeat the read. |
| `load_pending_checkpoint`, `format_review` | Check the store read or the application's summary formatter. Preserve the pending decision while investigating. |
| `verify_checkpoint` | Check for ambiguous handoff names, an unfinished input guardrail, changed policy, mismatched review IDs or a [missing tool](tool-approvals.md#a-worker-no-longer-has-a-pending-tool). [Verify the saved approval](tool-approvals.md#recover-after-a-restart) before repeating any action. |
| `claim_approval`, `load_accepted_approval` | [Recover the receipt](tool-approvals.md#recover-after-a-restart) with the original decisions. Check the new turn's state before opening a stream. |
| `retract_agent_output` | Check whether the rejected output is still visible in the thread. A failed deletion can leave previously streamed items in storage. |
| `on_turn_finished` | Recover the observer's work from the settled outcome. Leave the agent run alone. |
| `chatkit-http-send` | A `TimeoutError` can follow a successful save. Check the [delivery record](../api/turnspan/diagnostics.md#interpret-completion) and reload any completed reply. Check the [per-write deadline](http-delivery.md#bound-stalled-stream-writes) and proxy before changing model timeouts. |
| `encode_sse`, `save_cancelled_turn`, `settle_cancelled_sqlite_work` | Check what reached the client and what the store committed before the interruption. |

## Connect an application observer

Use `on_diagnostic` to collect individual failures and
`on_request_finished` to count completed requests. Both callbacks are
synchronous. This example uses one bounded queue. Provide a consumer in
your app to export records and track dropped events if the queue fills.

```python
from queue import Queue

from turnspan import Server
from turnspan.diagnostics import Diagnostic, RequestOutcome

reports: Queue[Diagnostic | RequestOutcome] = Queue(maxsize=256)


def observe(report: Diagnostic | RequestOutcome) -> None:
    reports.put_nowait(report)


def build_server(agent, store):
    return Server(
        agent,
        store=store,
        on_diagnostic=observe,
        on_request_finished=observe,
    )
```

The callback runs on the reporting path. Blocking network calls delay the
request. A callback exception, including a full queue, leaves the original
operation in control. Turnspan attempts a warning without forwarding the
exception text. Logs and callbacks are best effort. Persist business receipts
in the system that performs the action.

See the [diagnostic fields](../api/turnspan/diagnostics.md),
[JSON and OpenTelemetry examples](../api/turnspan/observability.md) and
[Python error reference](../api/turnspan/errors.md).
