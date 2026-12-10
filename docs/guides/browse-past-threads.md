# Let users browse past threads

Let users return to previous conversations, see readable titles in a history list, and decide which threads can be continued.

## Enable thread history in the client

The ChatKit React hooks support a built-in history view that lists past threads. History is enabled by default, but you can configure it explicitly when you create your ChatKit controller:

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

With `history.enabled: true`, ChatKit.js will:

- Fetch threads from your ChatKit server.
- Show them in a history list using `thread.title` when available.
- Let users click a past thread to load its items and continue the conversation.
- Let users delete and rename threads when the corresponding controls are enabled.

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

## Show readable titles in history

Threads start untitled. Give them short, descriptive titles so the history list is easy to scan.

### Set a title directly

From an authorized endpoint call `await store.patch_thread(thread_id, {"title": title}, context)`.
A streaming widget action can save the title and send it to the connected
browser in one step by yielding `await server.update_thread(turn, {"title": title})`.

## Decide which threads can be continued

By default, users can continue any past thread: selecting it in the history view loads its items and reuses the same thread when they send a new message.

Use `thread.status` to mark conversations that should no longer accept new messages. Locked and closed threads still appear in history, but the composer UI changes.

Use the locked state for a temporary pause and the closed state when the
conversation is finished.

| State   | When to use                                    | Input UI                                       | What the user sees |
|---------|------------------------------------------------|------------------------------------------------|--------------------|
| Locked  | Temporary pause for moderation or admin action | Composer stays on screen but is disabled; the placeholder shows the lock reason. | The reason for the lock in the disabled composer. |
| Closed  | Final state when the conversation is done      | The input UI is replaced with an informational banner.                  | A static default message or a custom reason, if provided. |

### Update thread status (lock, close, or re-open)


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

Thread status controls how the client displays the composer. Enforce your
write policy in the backend for locked or closed threads. Check it before
dispatching a write operation, or enforce it in your store transaction when a
thread could close concurrently. Use `prepare_user_message` for admission of new messages and authorize other operations in the endpoint.

