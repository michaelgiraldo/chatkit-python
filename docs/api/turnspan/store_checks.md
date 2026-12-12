# Store checks

Run these async checks against a disposable database to exercise an app’s
thread store, browser callbacks, approvals, or revision-safe widget edits.

Use [the two-store test example](../../guides/custom-store.md#check-your-apps-store)
with two users and two instances of the same adapter. Run `check_thread_store`
first, then add the checks for each capability your app enables.

::: turnspan.store_checks
