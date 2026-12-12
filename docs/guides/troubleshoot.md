# Troubleshoot a failed turn

Start with the **request reference**. If a visitor saw an error after a tool
ran, check what was saved before asking them to repeat the action. A timeout
can happen after a successful write.

## Find the request

1. Ask for the reference in Turnspan's recovery message or the
   `X-Request-ID` response header. The FastAPI adapter generates its own ID,
   including for a malformed request. Keep your proxy's request ID as a
   separate field if you need both.
2. Search your application's structured logs for `turnspan_request_id`. In
   Python you can also use `StreamingResult.request_id` or
   `current_request_id()` inside a server callback. Use the reference only for
   correlation. Authenticate the caller before reading a thread.
3. Read the operation, failure code and recovery recommendation. A request
   can have several records if cleanup also failed. A rejected request may
   have no turn ID. Use endpoint metrics for expected HTTP rejections.
4. When there is a turn, check the outcome using `on_turn_finished`,
   `StreamingResult.final_state` or an authorized store read. If the state
   is unavailable, keep the outcome unknown until you can verify it.

## Decide whether to repeat an action

Suppose a tool recorded a booking and the server timed out saving the reply.
The same `TimeoutError` permits several outcomes.

| What you verify | Safe next step |
| --- | --- |
| The store reports `COMPLETED` and the reply is visible | Reload the thread. The reply is already saved. |
| The turn is `WAITING` | Resume the pending [approval](tool-approvals.md), form or browser tool through the app. |
| The turn failed and the booking service has a receipt | Recover the booking result using that receipt. Repeating the tool could create a second booking. |
| A write cannot be confirmed | Check the database and the external system before sending another request. |
| Your app proves the action is safe to repeat | Offer a retry through your application. |

`allow_retry=False` tells ChatKit to disable visitor retries for that error. It does not set the
OpenAI client's HTTP retry limit (`max_retries`) or the Agents SDK's
model retry policy (`ModelSettings.retry`). Check both when one turn
produces several provider requests.

Turnspan does not replay tools automatically. A transaction can undo local
writes only. Use an idempotency key or durable receipt for each external
action. A key lets the receiving service recognize a repeated operation.

## Investigate by operation

| Operation | What to check |
| --- | --- |
| `prepare_user_message` | Check the application's validation service. The new message has yet to be accepted. |
| `verify_upload` | Verify that the caller owns the upload and that the file store can confirm it is complete. |
| `begin_turn`, `begin_retry` | Reload the thread before resubmitting. The message or retry may have been saved even if the store failed to confirm it. |
| `claim_client_tool`, `claim_pending_item` | Look for the accepted result and the next turn before repeating a callback or form submission. |
| `patch_thread`, `replace_widget_if_current` | Reload the thread or widget and compare its state with the requested change. |
| `convert_input` | Check the caller's current access to files and entities. A failed conversion leaves a retry's original answer intact. A new message may already be saved. |
| `load_model_history` | Check the conversation store and the scoped history query. |
| `run_agent` | Check the model, tools and guardrail services. A guardrail timeout can interrupt a stream here. Verify any external actions before retrying. |
| `validate_policy`, `agent_guardrail` | Check delivery settings and the final agent's guardrails. A policy rejection can follow tool execution. |
| `start_turn`, `finish_turn` | Read the turn and verify the current owner. A start or finish failure can leave an accepted or running turn. |
| `commit_model_reply`, `pause_for_approval` | Check the confirmed state and reload the saved reply or pending review when available. If `reconcile_turn` also failed, restore store access and repeat the read. |
| `load_pending_checkpoint`, `verify_checkpoint`, `format_review` | Distinguish a store read failure from an invalid saved binding or a failing summary formatter. Preserve the pending decision while investigating. |
| `claim_approval`, `load_accepted_approval` | [Recover the receipt](tool-approvals.md#recover-after-a-restart) with the original decisions. Check the new turn's state before opening a stream. |
| `retract_agent_output` | Check whether the rejected output is still visible in the thread. A failed deletion can leave previously streamed items in storage. |
| `on_turn_finished` | Recover the observer's work from the settled outcome. Leave the agent run alone. |
| `encode_sse`, `save_cancelled_turn`, `settle_cancelled_sqlite_work` | Check what reached the client and what the store committed before the interruption. |

## Connect an application observer

Use a short synchronous callback to send safe metadata to your monitoring
system. The example uses a bounded in-process queue. Provide a consumer in
your app to export records and track dropped events if the queue fills.

```python
from queue import Queue

from turnspan import Server
from turnspan.diagnostics import Diagnostic

reports: Queue[Diagnostic] = Queue(maxsize=256)


def observe(report: Diagnostic) -> None:
    reports.put_nowait(report)


def build_server(agent, store):
    return Server(agent, store=store, on_diagnostic=observe)
```

The callback runs on the reporting path. Blocking network calls delay the
request. A callback exception, including a full queue, leaves the original
operation in control. Turnspan attempts a warning without forwarding the
exception text. Logs and callbacks are best effort. Persist business receipts
in the system that performs the action.

See the [diagnostic fields](../api/turnspan/diagnostics.md) and
[Python error reference](../api/turnspan/errors.md).
