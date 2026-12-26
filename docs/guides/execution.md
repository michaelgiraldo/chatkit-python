# Recover an interrupted run

A visitor approves a booking, then loses the connection. Did the booking
succeed? The saved conversation tells you whether the reply was committed.
The booking service tells you whether the booking was made. Check both
before asking the visitor to try again.

## Find the right attempt

Keep the `thread_id` and `turn_id` from the [stream](../api/turnspan/server.md#streaming-results).
Use the same authenticated caller when the app reopens the store.

```python
async def inspect_attempt(server, thread_id, turn_id, context):
    status = await server.execution_status(thread_id, turn_id, context)
    return status.next_step, status.wait, status.effects
```

A **thread** is the conversation. An **execution** is one goal within it.
Each accepted continuation gets a new **attempt** and a new `turn_id`.
A **request** can read an existing receipt without starting anything.

| What happened | Execution | Revision | Attempt |
| --- | --- | --- | --- |
| Visitor asks for a booking | A | 0 | A waits for approval |
| Visitor approves | A | 1 | B runs the tool |
| App resubmits the same decision | A | 1 | B is still the only successor |
| Visitor sends a new message | C | 0 | C owns the next response |

After B starts, A can still have a saved state of `WAITING`. Only a
`current` attempt can offer an actionable wait. To follow the same goal
through requests, match `execution_id` and order by `revision` in the
[diagnostics](../api/turnspan/diagnostics.md).

## Choose the next step

Use [`ExecutionStatus.next_step`](../api/turnspan/execution.md) as
guidance. A second worker can change the state immediately after a read.
Each write checks ownership again.

| Next step | What the app should do |
| --- | --- |
| `OPEN` | Read the original stream. For a saved continuation, open the accepted successor through the matching approval, form or callback API. A duplicate [send receipt](respond-to-user-message.md#prevent-duplicate-sends-from-python) cannot start it. |
| `OBSERVE` | A worker claimed the attempt. Check its health and reload the status. An old `started_at` timestamp alone cannot establish that the worker stopped. |
| `ANSWER` | Read `wait`. Answer the current `APPROVAL`, `FORM` or `CLIENT_TOOL` through the corresponding API. |
| `VERIFY` | Inspect outstanding actions and confirm their outcomes before deciding whether to do more work. |
| `RELOAD` | Reload the published thread. A past wait may already have a successor. |

Closing an unopened message stream abandons that attempt. An unopened
continuation with a saved receipt stays available. A disconnect after a
commit leaves the saved reply intact. A failed [regeneration](../concepts/model-memory.md#retry-a-message)
leaves the original conversation available on reload.

## Track external writes

An [operation key](respond-to-user-message.md#prevent-duplicate-sends-from-python)
deduplicates the incoming Python request. Use a separate, stable key
for each business action inside the tool. Choose it from authorized app
state. A model-generated tool call ID can change on a retry.

In this example the app supplies a booking service and the approved draft
on the request context. The destination accepts an idempotency key and
can look up the result by that key.

```python
from agents import RunContextWrapper, function_tool

from turnspan.agents import AgentContext


@function_tool
async def book(ctx: RunContextWrapper[AgentContext]) -> str:
    app = ctx.context.request_context
    draft = await app.authorized_draft()

    async def apply(effect_id: str) -> str:
        await app.bookings.confirm(draft.id, idempotency_key=effect_id)
        return "Booking confirmed."

    return await ctx.context.run_effect(f"book-{draft.id}", apply)
```

1. Turnspan checks the running owner and reserves the action with outcome
   `UNKNOWN`. SQLite scopes the key to the caller and thread. A second
   reservation with that key fails before dispatch.
2. `apply` receives an opaque effect ID. Return only on confirmed success.
   Raise on an error or ambiguous result. Turnspan records `APPLIED`
   after a successful return. If a tool timeout becomes an ordinary SDK
   result, Turnspan still stops the run when the write is uncertain.
3. If the worker loses the acknowledgment or stops before saving the
   result, look up that ID at the destination. A timeout can leave an
   `UNKNOWN` receipt even when the destination succeeded.

`local_tool_starts` counts dispatch authorizations on this attempt.
It cannot prove the tool ran. `effects` includes reservations from all
attempts of the execution that used `run_effect`. An empty list says
nothing about untracked writes or provider-hosted tools. Deleting the
thread removes the receipts. Keep a separate business record if the action
must remain unique across threads or outlive the conversation.

## Retire a lost worker

Restrict recovery operations to authorized app code. After confirming
that the worker has stopped, call
`await server.interrupt_execution(thread_id, turn_id, context)`.
This fails the current running attempt, revokes its ownership and
discards provisional work. If another attempt took over or the reply
already settled, reload the status. Turnspan never restarts the tool.

An external request can still finish after the worker stops. Check the
destination using each uncertain receipt’s `effect_id`. Record a result
only when the destination can confirm it conclusively.

```python
async def record_verified_result(server, thread_id, receipt, context, applied: bool):
    return await server.resolve_effect(
        thread_id,
        receipt.turn_id,
        receipt.effect_id,
        context,
        applied=applied,
    )
```

Use `applied=False` only when the action definitively did not happen and
cannot still complete. Leave inconclusive receipts alone. Repeating the
same confirmation is safe. A contradictory confirmation raises
`ConflictError`. Both confirmed outcomes keep the key reserved. Any new
action requires a deliberate decision and a fresh key.
