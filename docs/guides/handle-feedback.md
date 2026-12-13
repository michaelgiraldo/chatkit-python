# Handle feedback

To record a rating, enable feedback in ChatKit and register a callback on
the server. Without a callback, Turnspan acknowledges `items.feedback` with
an empty JSON object and stores no rating.

## Enable feedback actions on the client

Enable [`threadItemActions.feedback`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/threaditemactionsoption/)
to show the thumbs-up and thumbs-down controls. Clicking one sends
`items.feedback`.

```tsx
const chatkit = useChatKit({
  // ...
  threadItemActions: {feedback: true},
});
```

## Register a feedback handler

Pass an async callback as `feedback=handler` when creating the server. Turnspan
checks that the caller can read the thread and that every requested item is
visible in that thread. If any target is unavailable, the FastAPI adapter
returns 404 and the callback never runs. On success, the callback receives
the original item IDs in order, including duplicates, and the authenticated
context. If your database expects one rating per item, deduplicate the IDs
before writing.

Your app chooses which item types accept feedback. The example below records
feedback on assistant messages. Scope the feedback write to the same owner
and thread, especially if permissions can change between the check and the write.

```python
from turnspan.models import AssistantMessageItem, FeedbackKind
from turnspan.server import Server


async def add_feedback(
    thread_id: str,
    item_ids: list[str],
    feedback: FeedbackKind,
    context: RequestContext,
) -> None:
    items = [
        await store.load_item(thread_id, item_id, context)
        for item_id in dict.fromkeys(item_ids)
    ]
    message_ids = [item.id for item in items if isinstance(item, AssistantMessageItem)]
    if not message_ids:
        return
    await record_feedback(
        thread_id=thread_id,
        item_ids=message_ids,
        sentiment=feedback,
        user_id=context.user_id,
    )


server = Server(agent, store=store, feedback=add_feedback)
```
