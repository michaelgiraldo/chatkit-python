# Model exchanges

`ModelHistory` stores private model input, tool calls, and results for
conversation replay. `HistoryBoundary` reconstructs the part of an exchange
that belongs to a continued run.

When `resets_history` is true, start replay at that exchange. Preserve older
exchanges for retries whose original predecessor comes before the reset.
See [model memory](../../concepts/model-memory.md) for replay and retention
and [custom stores](../../guides/custom-store.md) for persistence.

::: turnspan.memory
