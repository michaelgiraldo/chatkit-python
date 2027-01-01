# Conversation store

## Thread storage

The `ThreadStore` contract covers thread metadata, items, model history, and
turn state. `ThreadPatch` updates selected metadata fields. Use the
[custom store guide](../../guides/custom-store.md) to implement paging,
ownership checks, and transactions.

For retries, `load_retry_target` returns a `RetryTarget` containing the
selected user message and an opaque revision. After input conversion,
`begin_retry` checks the revision and stages a replacement. Publish the
new transcript and model history only on success.

A store can also support [operation keys](../../guides/respond-to-user-message.md#prevent-duplicate-sends-from-python).
Check the binding at lookup and again inside `begin_turn`, before any
mutation. A matching request returns an `OperationReceipt`. See
[execution and effect records](execution.md) for the recovery types.

## Browser tool callbacks

`ClientToolThreadStore` saves the pending browser item and its private
continuation. It claims the result once and can return the accepted
continuation on a retry of the same result.

## Live input

Before enabling `live_input`, add [`LiveInputStore`](../../guides/custom-store.md#store-live-input)
to your custom store. The [SQLite store](sqlite.md) includes the queue.

## Approval storage

`ApprovalThreadStore` saves the private agent checkpoint and its pending
review IDs. Implement `load_pending_checkpoint` for authorized server reads.
Use [`Server.pending_reviews`](server.md#approvals) to prepare display text.
For a new claim, `claim_approval` must match the supplied
`expected_checkpoint` inside the write transaction. A value of `None`
permits only an existing receipt to be returned.
When the app accepts a decision, the store records a successor
turn that can resume the paused run with the recorded decisions. An identical
submission returns the original receipt with the successor’s current state.
See [tool approvals](../../guides/tool-approvals.md).

::: turnspan.store
