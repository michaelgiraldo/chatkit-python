# SQLite conversation store

`SQLiteThreadStore` persists threads, model history, and pending interactions
for a single-host app. Install the `sqlite` extra and supply the authenticated
owner’s ID as `context.user_id`. SQLite uses this as the ownership boundary.
If each organization should have a separate history, use an ID for the
authenticated user's membership in that organization. A person ID shared across
two memberships lets that person see both organizations' threads in one list.

Pass a database file path. The store opens a new connection for each
operation, so `:memory:` and an empty path would lose the schema between
operations. The constructor rejects both. Use a temporary file for tests.

The constructor upgrades older databases to schema 4 when it opens them.
[Rehearse the upgrade](../../migrations/18-to-19.md#rehearse-a-restart)
before switching writers. Item pages and retries follow the order the store
accepted items, even when their creation timestamps differ.

If a request is cancelled during a database write, the store waits for the
worker's result. A newly accepted turn can be marked abandoned. Cancelling
a [duplicate send](../../guides/respond-to-user-message.md#prevent-duplicate-sends-from-python)
leaves the original turn active. Use the same operation key to check the result.

Thread deletion removes the transcript, private model history, execution
receipts and operation keys. Plan
[attachment cleanup](../../guides/upload-files.md#enforce-attachment-access-control)
separately for the attachment records and the files themselves.

::: turnspan.sqlite
