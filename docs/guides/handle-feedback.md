# Handle feedback

## Enable feedback actions on the client

Collect thumbs-up and thumbs-down feedback to help review answer quality. Enable [`threadItemActions.feedback`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/threaditemactionsoption/) to show the controls. ChatKit.js sends an `items.feedback` request when a user clicks them.

```tsx
const chatkit = useChatKit({
    // ...
    threadItemActions: {
        feedback: true,
    },
})
```

## Register a feedback handler

Pass an async callback as `feedback=handler` when creating the server. The request supplies the thread and item IDs. Resolve them with the authenticated request context before recording feedback.
Turnspan passes those IDs to the callback without loading the targets; the callback
must check ownership and the allowed item types before recording anything.

```python
from turnspan.models import AssistantMessageItem, FeedbackKind
from turnspan.server import Server


async def add_feedback(
    thread_id: str,
    item_ids: list[str],
    feedback: FeedbackKind,
    context: RequestContext,
) -> None:
    await store.load_thread(thread_id, context)
    items = [await store.load_item(thread_id, item_id, context) for item_id in item_ids]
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

This example records feedback on assistant messages. Change the allowed item types to match the feedback your app collects.
