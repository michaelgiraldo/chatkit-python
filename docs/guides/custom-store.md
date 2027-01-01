# Implement a custom conversation store

Use this guide when an app needs its own database adapter. For a
single-host deployment, the [packaged SQLite store](respond-to-user-message.md#use-the-packaged-sqlite-store)
already implements the contract.

## Store threads, turns, and model history

Subclass `ThreadStore` to persist threads, turn state, transcript items and
private model exchanges. Override `generate_thread_id` and `generate_item_id`
if you need external or deterministic identifiers. Import the exceptions
below from [`turnspan.errors`](../api/turnspan/errors.md).

| To support | Add to the base store |
| --- | --- |
| [Deduplicated Python sends](respond-to-user-message.md#prevent-duplicate-sends-from-python) | `load_operation` and a binding check inside `begin_turn` |
| [Forms and retries](#claim-forms-and-retry-messages) | `claim_pending_item` for forms, `load_retry_target` and `begin_retry` for retries |
| [File uploads](#bind-attachments-to-messages) | `AttachmentRecordStore` |
| [Browser tools](#implement-the-client-tool-lifecycle) | `ClientToolThreadStore` |
| [Human approvals](#store-pending-tool-approvals) | `ApprovalThreadStore` |
| [Corrections to a running agent](#store-live-input) | `LiveInputStore` when `live_input=True` |
| Widget edits | `load_widget_for_action` and `replace_widget_if_current` |
| Thread deletion | `delete_thread` |

Keep private model exchanges outside the transcript. Use `load_model_history`
to read the authorized predecessor of a running turn. Return whole committed
exchanges in order from the latest history reset, honoring `max_exchanges`.
A store request for zero exchanges returns only the last stored Responses ID.
See [model memory](../concepts/model-memory.md).

Keep exchanges passed to `stage_model_exchange` private until the turn
finishes successfully. Discard staged data on failure, cancellation, or
supersession.

Use `patch_thread` to update saved fields. Yield the result of
`Server.update_thread` when a connected client should see an edit. For
`load_thread_items(..., include_hidden=False)`, filter private items before
computing the page and its cursor.

When feedback is enabled, `require_feedback_targets` checks the thread,
each distinct item, and the registration of any pending client tool under
the caller's context. If your store applies additional visibility rules in
browser listings, enforce those rules in this method too. A store can batch
the reads and raise `NotFoundError` if any requested target is unavailable.

## Enforce thread status

Load the latest thread in the authenticated caller's scope and call
`turnspan.store.require_active_thread(thread)` inside the write transaction.
An unavailable thread raises `NotFoundError`. A locked or closed thread
raises `ThreadInactiveError`, a subclass of `ConflictError`.

- Check before accepting a turn, staging a retry, claiming a form,
  browser callback or approval, and before starting accepted work. Preserve
  pending input and persisted receipts when refusing new work.
- Add the keyword-only parameter `require_active: bool = False` to
  `patch_thread`. The server passes `True` for a browser rename. Authorized
  application patches can still reopen a thread.
- Check before deleting a thread or replacing a widget outside a running
  turn. Allow the current owner to settle a running turn.

The server checks the status it loads before calling input preparers and
widget handlers. Another worker can lock the thread after that read.
Run the [store checks](../api/turnspan/store_checks.md) with two instances
sharing a disposable database to verify your transaction boundaries.

## Admit a turn and commit its reply

Keep one current turn ID per authenticated thread. `begin_turn` saves the
trigger, supersedes the current turn, and cancels any pending callback in
one transaction. Include the keyword-only parameter `verified_attachments`
with a default of `()` in a custom store. The server passes an empty tuple
for text-only messages. A retry and a successful pending-item claim establish
their new owner in the same transaction as the history change.

Check ownership inside each turn-scoped write transaction. Another request
can take ownership between a separate read and write. Keep model and
network calls outside the transaction. Pass `turn.id` to app-managed store
writes that belong to the response. A transient event already in flight can
still reach the browser while a newer turn takes ownership.

Raise `turnspan.errors.TurnSupersededError` when `start_turn`,
`require_current_turn`, or a turn-scoped write finds that another turn
owns the thread. This tells an open stream to stop. Use its base class
`ConflictError` for other conflicts, such as a second attempt to start
the current turn. A late `finish_turn` returns the saved disposition.

Return the [execution identity](execution.md#find-the-right-attempt) from
`start_turn` in the exclusive start transaction. A new execution uses its
first turn ID and revision zero. When claiming the current wait, save the
same execution ID and increment the revision once. An older form submitted
after a different execution finishes starts a new execution.

Implement `require_running_turn(thread_id, turn_id, context, *, starting_tool=False)`.
Read the current turn ID and state in the caller’s scope. Raise
`TurnSupersededError` unless the ID matches and the state is `RUNNING`.
For `starting_tool=True`, count the dispatch authorization in that same
transaction. This count cannot prove an external action succeeded.
Keep `require_current_turn` for delivery of a committed reply. The same
turn can still send its last event after it finishes.

Implement `commit_model_reply` as one write transaction. Check the running
owner, insert the final assistant item, and commit the native model exchange.
Mark the turn completed in that same transaction. This includes agent runs
started by a widget. The final reply can reach the browser just before a
disconnect. Closing the stream must preserve the saved outcome.

When a streaming guardrail rejects output, Turnspan calls
`delete_thread_items` before sending removal events to the browser.
The base implementation deletes items individually. Override it to remove
the rejected run's items and cancel their pending callbacks in one
transaction if partial retraction would be unsafe for the app.
[Reviewed text and streaming](respond-to-user-message.md#deliver-reviewed-text)

Use [`finish_turn_state`](../api/turnspan/turns.md)
to calculate a terminal transition after reading the saved state and current
ownership inside the store transaction. The helper leaves superseded turns
alone. Closing an ordinary accepted stream before it starts marks it
abandoned. Accepted successors for approvals, forms and browser tools can
be opened again if a delivery attempt closes before the turn starts.

A current `WAITING` turn must have a pending input. Reject an explicit wait
without one. When cancelling a browser call or deleting a pending request,
check for other pending inputs under the same lock. If the last one is gone,
cancel the waiting turn and discard its retry candidate in that transaction.
A direct form claim without a successor completes the waiting turn when it
answers the final input. Leave running turns to their producers.

## Preserve evidence across restarts

Read `execution_status` in one snapshot. Report the wait reason only for
a current waiting attempt. Include all effect receipts for that execution.
For `interrupt_execution`, check the current running owner, fail it and
revoke ownership in a single transaction. Preserve the receipts.

In `reserve_effect`, check the running owner and insert a unique reservation
per caller, thread and action key with an opaque ID and `UNKNOWN` outcome.
In `resolve_effect`, match the caller, thread, original attempt and effect
ID. Allow identical confirmations and reject conflicting ones, even after
ownership changes. Delete the records with their thread.
[Recovery example](execution.md#track-external-writes)

## Claim forms and retry messages

If a visitor submits an older form from a second tab while a newer reply is
starting, running or waiting for an approval, form or browser tool result,
the FastAPI adapter returns HTTP 409. Preserve both the newer work and
the original pending form. To implement this behavior, save the
issuing turn ID with the form. Compare it with the active turn inside the
transaction that claims the form. A form issued by the active turn can be
answered immediately. Once the newer reply finishes, an older pending form
can be submitted again.

`claim_pending_item` receives keyword arguments `submission` and
`next_turn_id`. Store the original `StructuredInputSubmission`, the
answered or skipped item, and the accepted successor together. Return
the successor ID. On replay, the server may already have read the
answered item. Check for an existing receipt before requiring pending
status. An identical submission returns the original ID, even after the
successor finishes. Raise `ConflictError` for a different submission.
Compare the full input because two submissions can produce the same
displayed answer to a single-choice question.

Retries use two store operations so application I/O runs outside the write
transaction.

1. `load_retry_target(thread_id, item_id, context)` returns a
   `RetryTarget(message, revision)` from one scoped read. Check the user
   message and its attachments. The opaque revision must change if the selected
   message, file references, current owner or branch changes.
2. Turnspan converts the input once under the current caller. An unsupported
   attachment or a failed tag lookup leaves the thread intact if the
   converter raises an exception. Returning a substitute accepts that input.
3. `begin_retry(thread_id, turn_id, context, *, target)` checks the revision,
   user and attachment bindings again in the write transaction. Reject stale
   input with `ConflictError`. Otherwise stage a candidate, cancel the old
   callback, supersede the old owner and accept the new turn together.

Keep the published branch readable. Give the candidate the selected message's
original model predecessor before applying any history reset or exchange
limit. Hide provisional output from ordinary reads, including cursor lookups.
Keep form and browser tool requests available for resumption. Carry the
candidate through approval, form and browser tool continuations.

Commit the replacement, its private history and successful settlement in one
transaction. On failure, cancellation, abandonment or supersession, discard
only the candidate. Keep tool receipts separate so discarding a candidate
cannot repeat an external action. Delete candidate data with its thread.

SQLite reserves the thread's item order for the running retry. The app can
withdraw a pending form or browser call from a waiting candidate. Other
unscoped item writes and edits to published items raise `ConflictError`
until the retry settles or another turn supersedes it. Other stores can use separate
branches and a conditional publish. Test a retry beyond one batch and stop
a second retry before reading its first event.

## Bind attachments to messages

To support uploads, pass an `AttachmentService` backed by an
`AttachmentFileStore`. Inherit from `AttachmentRecordStore` on the
conversation store and bind verified files in the transaction that accepts the message.
Supply the service's `prepare_upload` callback for two-phase uploads.
[Attachment setup](upload-files.md#configure-an-upload-strategy)

## Implement the client tool lifecycle

Extend `ClientToolThreadStore` from `turnspan.store` to enable browser tool
callbacks. It requires the registration, claim, lookup, status, and cancellation
methods below in addition to the `ThreadStore` contract. Apps that serve text
or structured input can use `ThreadStore` directly.

Keep the browser's `ClientToolCallItem` in the transcript and the
`ClientToolInvocation` in private storage, keyed by the same authenticated
owner, thread, and item ID. The private record holds the original turn ID,
provider call ID, and any native model data. Round-trip the complete
`model_continuation`, including its `exchange`. Treat the versioned payload
as opaque. Apply your application's model-history access and retention
rules to that record.

- In `register_client_tool_call`, verify the originating turn is current
  and running, then insert both records and the pending status in one
  transaction. Reject another pending call in the same thread, reuse of
  a callback ID, and attempts to write a tool item through ordinary
  transcript methods.
- In `claim_client_tool`, load the exact scoped item by ID and verify the
  pending status and originating turn ownership. In the same transaction
  save the completed item and lifecycle status, accept the successor, and link it
  as `continuation_turn_id`. Return the thread, completed item, and private
  invocation to the server. A repeat with the same JSON output returns
  that invocation and its saved successor ID. Reject a changed output.
  Leave an accepted successor recoverable if the request closes before start.
- Expose `load_client_tool_status` and `load_client_tool_invocation` only
  through the authorized store. From the invocation, use its
  `continuation_turn_id` with `load_turn_state` to tell whether the
  accepted callback's agent ran.
- In `begin_retry`, cancel the pending call as part of the retry.
  In `delete_thread_item`, cancel the pending call if its item is deleted.
  Keep lifecycle records after retry or item deletion so
  `load_client_tool_status` can still report their state. In
  `delete_thread`, remove those records with the rest of the thread.
- In browser-visible pagination (`include_hidden=False`), exclude pending
  tool items with cancelled or unregistered callbacks before calculating
  the page and cursor.
- Make `cancel_client_tool_call` safe to repeat. It cancels only the
  specified pending ID. If the call is already completed or cancelled, or a
  different ID is pending, keep that state unchanged. ChatKit uses this
  during cleanup when a stream fails to finish its browser-tool handoff.
  Finishing a current turn without a handoff also closes its pending
  callback.

Test concurrent claims and verify that cancellation and completion remain
effective after reopening durable storage. Treat the returned tool output
as client input before using it in any application decision.

## Store live input

For [live corrections](respond-to-user-message.md#correct-a-running-agent),
inherit from `LiveInputStore` alongside `ThreadStore`. Have `live_input_queue`
return a fresh `agents.run_input_queue.RemoteRunInputQueue` handle for
each call. Keep the SDK’s private fields separate for each caller, thread
and turn.

For producer writes, verify the thread is active and the turn still owns
it in the same transaction that checks the queue head and applies the
changes. Allow the original consumer to finish cleanup after cancellation.
Delete the queue with its thread.

## Store pending tool approvals

Implement `ApprovalThreadStore.load_pending_checkpoint(thread_id, turn_id, context)`
to return the exact private `ApprovalCheckpoint` saved by `pause_for_approval`.
If you store fields in separate columns, preserve `argument_binding` so a
new worker can [verify the effective arguments](tool-approvals.md#the-effective-arguments-changed).
Check the owner, thread, current turn and waiting state in the same read.
Raise `NotFoundError` for an inaccessible thread and `ConflictError` when the
approval is no longer pending. The inherited `load_pending_approval` returns
just the review IDs.

Keep checkpoint payloads in trusted server storage. Use
[`Server.pending_reviews`](tool-approvals.md)
to format calls for an authorized reviewer. Recheck ownership and the
pending state inside `claim_approval` before accepting a new decision.

The server supplies the keyword-only `expected_checkpoint` it verified.
Look up an existing receipt first. For a new claim, compare the complete
stored checkpoint with that value within the write transaction. A stale
value or `None` must raise `ConflictError` without creating a successor.
A value of `None` permits only an existing receipt to be returned.
[Port a Turnspan 16 store](../migrations/16-to-17.md#port-a-custom-approval-store).

Require one boolean per review ID. Save the decisions, receipt and accepted
successor together. Return the original successor and its current state for
an identical replay. Raise `ConflictError` for changed decisions. After a
restart, `load_accepted_approval` reads the private input for the current
accepted successor. Only `start_turn` grants permission to execute it.

## Use one ordering for history and retries

Assign each item a stable position when the store first accepts it. Record
the model predecessor for a user message in the same transaction. Use that
position for history pages, cursor lookups and retry boundaries. Edits keep
their position. Keep `created_at` for display.

A slow input check can let a later message finish first. Test that ordering
and a retry at a page boundary, including messages with identical timestamps.

## Check your app's store

Run `check_thread_store` for every thread store, including text-only apps. It
checks user isolation, turn ownership, native model history, and concurrent
patches. It reloads a message accepted by `begin_turn` and the completed
reply. For forms, it checks competing answers, successor IDs, replay,
and changed submissions. It follows history cursors in both directions through interleaved
visible items and app and SDK context notes. Each visible item
must appear exactly once, and a browser cursor must never expose a private
item ID. Set `check_structured_input=False`, `check_retry=False`, or
`check_thread_deletion=False` for features your app leaves disabled.

For browser tools, also run `check_client_tool_store` to verify private
invocations, exact callback claims, cancellation, and visible history. It
accepts the same flags for retry and thread deletion.

For widget edits, run `check_widget_store` on two connections to exercise
revision checks and competing writes.

For human tool approvals, run `check_approval_store` against the two store
connections. It verifies owner isolation, replay of identical decisions, and
that two workers cannot start the same approved continuation.

Run these checks against a disposable database. The example uses two SQLite
store instances. Substitute your own adapter to check its implementation. Each
check creates a synthetic thread.
With `check_thread_deletion=False`, remove the test database after the checks.

If your request context holds mutable state, pass a `context_factory` to
each check. It receives the visitor's template and returns a new context
with the same user and tenant identity. Two submissions from one visitor
then have separate request state. Operations within a single simulated turn share their
context. Omitting the factory reuses the supplied contexts.

```python
from dataclasses import dataclass

import pytest

from turnspan.sqlite import SQLiteThreadStore
from turnspan.store_checks import (
    check_approval_store,
    check_client_tool_store,
    check_thread_store,
    check_widget_store,
)


@dataclass(frozen=True)
class RequestContext:
    user_id: str


def new_request(template: RequestContext) -> RequestContext:
    return RequestContext(user_id=template.user_id)


@pytest.mark.asyncio
async def test_app_store(tmp_path):
    path = tmp_path / "contract.sqlite3"
    store = SQLiteThreadStore[RequestContext](path)
    peer = SQLiteThreadStore[RequestContext](path)
    user = RequestContext(user_id="example-user")
    other = RequestContext(user_id="other-example-user")
    await check_thread_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
    await check_approval_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
    # Include these checks for stores that support widget edits or browser tools.
    await check_widget_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
    await check_client_tool_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
```

Supply independent store instances sharing the test database so the two
calls can contend across connections. The SQLite example runs those
transactions in separate workers. An adapter that calls a synchronous
driver directly on the event loop runs the calls in sequence.
