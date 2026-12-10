# SQLite conversation store

`SQLiteThreadStore` persists threads, model history, and pending interactions
for a single-host app. Install the `sqlite` extra and supply the authenticated
owner’s ID as `context.user_id`.
The store scopes records by this ID alone. If user IDs can repeat across tenants
sharing the database, supply an owner ID that is unique across those tenants.

::: turnspan.sqlite
