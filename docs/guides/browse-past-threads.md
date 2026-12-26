# Let users browse past threads

Let users return to previous conversations, see readable titles in a history
list, and decide which threads can be continued.

## Enable thread history in the client

History is enabled by default. The React hook lets you choose whether to
offer delete and rename controls.

```tsx
const chatkit = useChatKit({
  // ...
  history: {
    enabled: true,
    showDelete: true,
    showRename: true,
  },
});
```

ChatKit fetches the caller's threads and displays `thread.title` when
available. Selecting a thread loads its items.

Set `history.enabled: false` to hide the history UI. Your store still persists
the current conversation.

Set `showDelete: true` only if your app allows deletion and your `ThreadStore`
implements `delete_thread`. Renaming uses the store's `patch_thread` method.
The packaged SQLite store removes the thread and its items. Your app manages
attached files and attachment records separately.
[Data retention](prepare-your-app-for-production.md#handle-pii-and-data-retention)

When you reopen a thread, `threads.get_by_id` returns its metadata and the
first page of up to 20 visible items, oldest first. The browser fetches the
rest with `items.list`. In a custom client, while `has_more` is true, use the
returned page’s `after` cursor and set `order` to `"asc"` on each request.
Omitting `order` makes `items.list` read in descending order.

This page size controls the browser display. The agent uses
[model exchanges](../concepts/model-memory.md) for its conversation history.

## Show readable titles in history

Threads start untitled. Give them short, descriptive titles so the history list is easy to scan.

### Set a title directly

From an authorized endpoint call `await store.patch_thread(thread_id, {"title": title}, context)`.
A streaming widget action can save the title and send it to the connected
browser in one step by yielding `await server.update_thread(turn, {"title": title})`.

## Decide which threads can be continued

When the user selects an active thread, ChatKit loads its items and reuses
the thread ID for the next message. Change `thread.status` to pause or close
the composer. The thread stays in history. Turnspan also checks the saved status
[on the server](#block-server-side-work-when-locked-or-closed).

| State | When to use | What the user sees |
| --- | --- | --- |
| Locked | Temporary pause for review | Disabled composer showing the reason |
| Closed | Conversation finished | Banner with a default message or your reason |

### Update thread status (lock, close, or re-open)

Choose the transition that applies in your authorized endpoint.

```python
from turnspan.models import ActiveStatus, ClosedStatus, LockedStatus

# lock (temporary pause)
await store.patch_thread(
    thread.id, {"status": LockedStatus(reason="Escalated to support.")}, context
)

# close (final state)
await store.patch_thread(
    thread.id, {"status": ClosedStatus(reason="Resolved.")}, context
)

# re-open
await store.patch_thread(thread.id, {"status": ActiveStatus()}, context)
```

To update the connected client, yield the event returned by
`await server.update_thread(turn, {"status": status})`.
The server uses the active turn to scope the write. Calling the store directly only saves the status.

After a separate endpoint saves a title or status, the browser can request a
refresh with `chatkit.fetchUpdates()`. The ChatKit web component can reuse a
cached thread read. If the old value persists, reload the page and reopen the
thread. Enforce the saved status in the backend even when a visitor still sees
an enabled composer. [Upstream browser report](https://github.com/openai/chatkit-js/issues/220)

### Block server-side work when locked or closed

The SQLite store rejects new messages, retries, form submissions, widget
actions, browser tool results and approval claims on inactive threads.
Visitors can read the transcript and leave feedback. They cannot rename
or delete the thread. The FastAPI adapter returns HTTP 409 on a conflict
before streaming starts.

If a thread closes between acceptance and the first read, the stream sends
an error with retries disabled. A message without a running worker becomes
`abandoned`. An accepted receipt stays available after reopening. A review
already recorded can still return the same receipt. A running turn can
finish, including a turn that closed its own thread.

Your app still authenticates users and controls who may change status.
A status change cannot undo external work already started by a tool or
an action. If you use a [custom store](custom-store.md#enforce-thread-status),
check the current status in the transaction that accepts the work.
