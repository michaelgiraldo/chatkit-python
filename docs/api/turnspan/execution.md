# Execution status and receipts

Call `await server.execution_status(thread_id, turn_id, context)` to read
a scoped snapshot, including the active wait and external write receipts.
A delivery can finish before the app knows whether the action succeeded.
Follow the [recovery guide](../../guides/execution.md) before replacing a worker.

- `ExecutionAttempt` identifies a successful start. `ExecutionStatus`
  extends it with saved state and guidance for the caller.
- `EffectReceipt` tracks one external action through settlement.
- `OperationBinding` and `OperationReceipt` let a [store](store.md)
  deduplicate incoming Python commands.

::: turnspan.execution
