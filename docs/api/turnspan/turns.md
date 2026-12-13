# Turns and action results

A `Turn` carries the typed input, thread snapshot, ID and authenticated
context for one interaction. Streaming [widget actions](../../concepts/actions.md)
receive this object and yield `ActionResult` values.

| Type | When to use it |
| --- | --- |
| `TurnState` | Read the store's record, including a turn that is `ACCEPTED` or `RUNNING`. |
| `TurnOutcome` | Observe the outcome of a started turn through [`on_turn_finished`](../../guides/respond-to-user-message.md#observe-the-turn-outcome). |

Closing a new message stream before the first read can leave the turn
`ABANDONED`. An unopened [approval](../../guides/tool-approvals.md), form or
browser tool continuation stays available for another reader. Neither case
runs the completion callback.

::: turnspan.turns
