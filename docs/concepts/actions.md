# Actions

ChatKit actions are interaction events triggered by widgets or client code that let the client and server run logic or start a model response independently of user messages.

Every action needs a non-empty `type`. The browser can omit `payload` for an action
with no arguments. When constructing a typed `Action` in Python, pass the declared
payload explicitly, including `None` if the action accepts it.

Use `Action.create()` to build a widget action from one literal string name or
a type alias for that literal. The factory validates the payload and serializes
it using the declared action model, including its field serializers and aliases.
`ActionConfig.payload` contains the resulting JSON-compatible value. Keep the
original Python payload if you need to reuse it in your application.

```python
from typing import Literal

from turnspan.actions import Action

type ArchiveName = Literal["archive"]
archive_action = Action[ArchiveName, None].create(None)
```

## Widget actions

Configure a widget action on a component such as `Button.onClickAction`.
The server receives the action name, its optional payload, and the sender
when the client supplies a widget item ID. Actions go to the server by
default. Set `handler: "client"` to handle an action in the browser.

### Server-handled actions

Register the handler by name in `Server(agent, store=store, stream_actions={name: handler})`.
The handler takes the current turn. Read the incoming action and optional
widget from `turn.input.action` and `turn.input.sender`. The FastAPI adapter
returns HTTP 422 for unregistered streaming actions. Use `turn.id` for
direct store writes so the store can verify that the action still owns the
thread. Validate and authorize the payload before acting on it. A streaming handler yields `ActionResult` values.

- Yield `TextReply(text)`, `ShowWidget(widget)`, or `ShowForm(inputs)` to publish a message, widget, or structured form. Turnspan allocates the item ID and saves it.
- Yield `ReplaceWidget(sender, widget)` to edit the action’s sender. Turnspan checks the revision it read for this action.
- Yield `RunAgent(text)` to run the configured agent with an authorized prompt and the thread's private model history. Each action can request one run.
- Yield `ProgressUpdateEvent` or `ClientEffectEvent` for transient UI work. To save and publish a thread metadata change, yield the result of `await server.update_thread(turn, patch)`.

Turnspan translates these results into the ChatKit browser protocol.

### Client-handled actions

When you set `handler: "client"`, the action flows into the client SDK’s `widgets.onAction` callback so you can do immediate UI work such as opening dialogs, navigating, or running local validation. Client handlers can still forward a follow-up action to the server with `chatkit.sendCustomAction()` after local logic finishes. The server thread stays unchanged unless you explicitly send that follow-up action or a message.

### Sync server-handled actions

To run a widget action while a response is streaming, set `"streaming": false` in JSON or `streaming=False` in Python. Register a handler in `sync_actions`. The handler receives `(thread, action, sender, context)` and returns one response.

A sync handler can return three outcomes.

| Handler result | Browser and storage behavior |
| --- | --- |
| `ReplaceWidget(sender, widget)` | Turnspan checks the sender’s stored revision, saves the replacement, then sends the updated widget. Reloading shows the saved value. |
| `PreviewWidget(sender, widget)` | Show a temporary change in the calling browser. Reloading restores the stored value. |
| `None` | Acknowledge the action with an empty JSON object. |

```python
from turnspan.turns import ReplaceWidget
from turnspan.widgets import Card, Text


async def mark_done(thread, action, sender, context):
    if sender is None:
        return None
    return ReplaceWidget(sender, Card(children=[Text(value="Done")]))
```

If two handlers read the same revision, only one durable edit can succeed.
The other receives a conflict. Reload the widget before deciding whether to
submit another action. Turnspan runs each handler once per request. An app
that performs an external action owns the idempotency of that operation.

Custom stores serving widget senders implement `load_widget_for_action`
and `replace_widget_if_current`. Read the item and revision together.
Compare the revision, check the optional active turn, and write the new
widget and a fresh revision in a single transaction. A replacement updates
only the widget root. The existing item ID and creation time survive.
Run `turnspan.store_checks.check_widget_store` on a disposable store to test
user scoping and two writers attempting the same revision.

## Client-sent actions using the chatkit.sendCustomAction() command

Your client integration can also initiate actions directly with
`chatkit.sendCustomAction(action, itemId?)`, optionally tied to a widget item.
Turnspan dispatches the action by name to a handler in `stream_actions`.
The handler receives a turn with `WidgetActionTurn` input and can yield
widgets, messages, or client effects. Use this when a flow starts outside a
widget or after a client-handled action.

## Related guides

- [Build interactive responses with widgets](../guides/build-interactive-responses-with-widgets.md)
