# Actions

An action lets a widget or the host app trigger work without sending a user
message. Choose the handler based on whether you need a new turn.

| Goal | Registration | Effect |
| --- | --- | --- |
| Open a dialog or navigate | `widgets.onAction` in the frontend | Runs in the browser |
| Edit or preview the sender during a response | `sync_actions` on the server | Returns one result without starting a turn |
| Stream a reply, run the agent, or show a form | `stream_actions` on the server | Starts a turn and supersedes any active turn on that thread |

Every action needs a non-empty `type`. The browser can omit `payload` for an action
with no arguments. When constructing a typed `Action` in Python, pass the declared
payload explicitly, including `None` if the action accepts it.

Use `Action.create()` to build a widget action from one literal string name or
a type alias for that literal. The factory validates the payload and serializes
it using the declared action model, including its field serializers and aliases.
`ActionConfig.payload` contains the resulting JSON-compatible value. Keep the
original Python payload if you need to reuse it in your application.
The browser sends an [`IncomingAction`](../api/turnspan/actions.md) with
an untyped payload. Validate it again before performing any work.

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
The handler takes a `Turn` with `WidgetActionTurn` input. Read the incoming
action from `turn.input.action` and its widget, if present, from
`turn.input.sender`. Check that the caller may perform the action and validate
the payload. Use `turn.id` for any direct store writes that require current
turn ownership. A streaming handler yields `ActionResult` values. The FastAPI
adapter returns HTTP 422 for an unregistered action.

- Yield `TextReply(text)`, `ShowWidget(widget)`, or `ShowForm(inputs)` to
  publish a message, widget, or structured form. Turnspan allocates the item ID
  and saves it.
- Yield `ReplaceWidget(sender, widget)` to edit the action’s sender. Turnspan
  checks the revision it read for this action.
- Yield `RunAgent(text)` to run the configured agent with an authorized prompt
  and the thread's private model history. Each action can request one run.
- Yield `ProgressUpdateEvent` or `ClientEffectEvent` for transient UI work. To
  save and publish a thread metadata change, yield the result of
  `await server.update_thread(turn, patch)`.

Turnspan translates these results into events for the ChatKit web component.

### Client-handled actions

Set `handler: "client"` to handle the action in `widgets.onAction`. Use it
to open a dialog, navigate, or validate a form in the browser. To follow up
with server work, send a message or call `chatkit.sendCustomAction()`.

### Sync server-handled actions

Set `"streaming": false` in JSON or `streaming=False` in Python and register
the handler in `sync_actions`. This async function receives
`(thread, action, sender, context)` and returns one of three results.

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
The FastAPI adapter returns HTTP 409 for a synchronous conflict. A streaming
handler can encounter a stale revision after the stream opens. Check the
[stream outcome](../guides/troubleshoot.md) and reload the widget before
submitting another action. A widget revision protects the saved widget.
Use a separate idempotency key for external changes.

Custom stores serving widget senders implement `load_widget_for_action`
and `replace_widget_if_current`. Read the item and revision together.
Compare the revision, check the optional active turn, and write the new
widget and a fresh revision in a single transaction. A replacement updates
only the widget root. The existing item ID and creation time survive.
Run `turnspan.store_checks.check_widget_store` on a disposable store to test
user scoping and two writers attempting the same revision.

## Start an action with `sendCustomAction`

Your client integration can also initiate actions directly with
`chatkit.sendCustomAction(action, itemId?)`, optionally tied to a widget item.
Turnspan dispatches the action by name to a handler in `stream_actions`.
The handler receives a turn with `WidgetActionTurn` input and can yield
widgets, messages, or client effects. Use this when a flow starts outside a
widget or after a client-handled action.

## Related guides

- [Build interactive responses with widgets](../guides/build-interactive-responses-with-widgets.md)
