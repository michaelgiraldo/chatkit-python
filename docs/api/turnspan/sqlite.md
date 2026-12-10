# SQLite conversation store

`SQLiteThreadStore` persists threads, model history, and pending interactions
for a single-host app. Install the `sqlite` extra and supply the authenticated
owner’s ID as `context.user_id`. SQLite uses this as the ownership boundary.
If each organization should have a separate history, use an ID for the
authenticated user's membership in that organization. A person ID shared across
two memberships lets that person see both organizations' threads in one list.

::: turnspan.sqlite
