# Store checks

Run these async checks against a disposable database to exercise an app’s
thread store, browser callbacks, approvals, or revision-safe widget edits.

Use [the two-store test example](../../guides/custom-store.md#check-your-apps-store)
with two users and two instances of the same adapter. Run `check_thread_store`
first. It checks exclusive starts, the difference between running and
settled owners, and [recovery after an interruption](../../guides/execution.md#retire-a-lost-worker).
It also verifies that only the original caller can inspect the attempt
and that evidence survives a change of ownership. Add the checks for each
capability your app enables.

::: turnspan.store_checks
