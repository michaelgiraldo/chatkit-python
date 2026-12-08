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

from chatkit.actions import Action

type ArchiveName = Literal["archive"]
archive_action = Action[ArchiveName, None].create(None)
```

## Widget actions

Configure a widget action on a component such as `Button.onClickAction`.
The server receives the action name, its optional payload, and the sender
when the client supplies a widget item ID. Actions go to the server by
default. Set `handler: "client"` to handle an action in the browser.

### Server-handled actions

Register the handler by name in `ChatKitServer(stream_actions={name: handler}, ...)`.
The handler takes the current turn. Read the incoming action and optional
widget from `turn.input.action` and `turn.input.sender`. The FastAPI adapter
returns HTTP 422 for unregistered streaming actions. Use `turn.id` for
direct store writes so the store can verify that the action still owns the
thread. The handler can stream widget or message updates and start an agent
response. Validate and authorize the payload before persisting it. Save
important interactions as hidden context if the model needs them on the next turn.

### Client-handled actions

When you set `handler: "client"`, the action flows into the client SDK’s `widgets.onAction` callback so you can do immediate UI work such as opening dialogs, navigating, or running local validation. Client handlers can still forward a follow-up action to the server with `chatkit.sendCustomAction()` after local logic finishes. The server thread stays unchanged unless you explicitly send that follow-up action or a message.

### Sync server-handled actions

To run a widget action while a response is streaming, set `"streaming": false` in JSON or `streaming=False` in Python. Register a handler in `sync_actions`. The handler receives `(thread, action, sender, context)` and returns one response.

Return a [`SyncCustomActionResponse`](../api/chatkit/events.md#chatkit.events.SyncCustomActionResponse) with `updated_item` to replace the item in the browser. Call `await store.save_item(thread.id, updated_item, context)` if the replacement should survive a reload.

Return `SyncCustomActionResponse()` when the action has no visible update.
If `updated_item` contains a `HiddenContextItem` or `SDKHiddenContextItem`,
Turnspan filters it and sends the same empty JSON response (`{}`).

## Client-sent actions using the chatkit.sendCustomAction() command

Your client integration can also initiate actions directly with
`chatkit.sendCustomAction(action, itemId?)`, optionally tied to a widget item.
Turnspan dispatches the action by name to a handler in `stream_actions`.
The handler receives a turn with `WidgetActionTurn` input and can yield
widgets, messages, or client effects. Use this when a flow starts outside a
widget or after a client-handled action.

## Related guides

- [Build interactive responses with widgets](../guides/build-interactive-responses-with-widgets.md)
