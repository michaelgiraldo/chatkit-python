# SQLite conversation store

`SQLiteThreadStore` persists threads, model history, and pending interactions
for a single-host app. Install the `sqlite` extra and supply the authenticated
owner’s ID as `context.user_id`.

::: turnspan.sqlite
