# Build interactive responses with widgets

Choose a starting point for the widget and a handler for the interaction.

- [Build a widget in Python](#build-widgets-in-python) with the base package
  or [load an exported template](#build-widgets-with-widgettemplate) with the
  `templates` extra.
- [Show a widget from an action](#show-a-widget-from-an-action) or
  [stream one from an agent tool](#stream-widgets-from-tools).
- [Handle a click](#handle-widget-actions) or
  [collect form values](#create-custom-forms-with-widgets).

## Design widgets in ChatKit Studio

Design a widget in [ChatKit Studio](https://widgets.chatkit.studio). Populate
the **Data** panel with synthetic values to preview the layout. Click
**Export** to download the `.widget` file. Review the export for private
sample data before committing it. Load only trusted templates because
Turnspan executes their Jinja expressions.

## Build widgets with `WidgetTemplate`

Add the `templates` extra to your Turnspan installation to render exported
`.widget` files. Load the file with `WidgetTemplate.from_file` and pass your
runtime data to `.build()`.

Export your own template from ChatKit Studio before running this example. The
code expects `widgets/channel_message.widget` beside the Python module and
template fields named `user_name` and `message`. Adjust the path and field
names to match your export. Relative paths without `__file__` resolve from
the working directory.

```python
from pathlib import Path

from turnspan.templates import WidgetTemplate

message_template = WidgetTemplate.from_file(
    Path(__file__).parent / "widgets" / "channel_message.widget"
)


def build_message_widget(user_name: str, message: str):
    return message_template.build({
        "user_name": user_name,
        "message": message,
    })
```

`WidgetTemplate.build` accepts plain dicts or Pydantic models and returns a
`WidgetRoot`. For version `1.0` exports, it checks the data against any
[embedded schema](../api/turnspan/templates.md) before rendering and
validates the output tree. Check URLs and permissions in your app.
Use the same method for `Basic` entity preview templates.

## Build widgets in Python

Use named builders for editor completion and field validation when writing
widgets in code. Builders reject unknown properties and require component
objects for their children. `stream_widget` accepts a `Card` or `ListView` directly. Call
`.build()` to get the `WidgetRoot` for a manually constructed `WidgetItem` or
root replacement event. A child builder such as `Text` also provides `.build()`
for manually constructed component replacement events.

```python
from turnspan.widgets import Card, Text

widget = Card(children=[Text(value="Your order is ready.")]).build()
```

For a widget tree supplied as JSON, use `WidgetRoot.model_validate(data)`.
To insert a raw child in a builder that accepts arbitrary components, first
construct it with `WidgetComponent.model_validate(data)`. These canonical
models preserve extension properties and explicit JSON nulls.

## Show a widget from an action

A registered server action can publish a widget without running the agent.
Yield a `ShowWidget` result. Turnspan generates the item ID and saves the
widget before publishing it to the browser.

```python
from turnspan.turns import ShowWidget


async def show_message(turn):
    yield ShowWidget(build_message_widget(user_name="Support", message="Hello!"))
```

## Stream widgets from tools

Call `ctx.context.stream_widget` from an Agents SDK function tool during
streaming delivery. Return a separate tool result if the model needs the
displayed values in [model memory](../concepts/model-memory.md).

```python
from agents import RunContextWrapper, function_tool
from turnspan.agents import AgentContext


@function_tool(description_override="Display a sample widget to the user.")
async def sample_widget(ctx: RunContextWrapper[AgentContext]):
    message_widget = build_message_widget(user_name="Harry Potter", message="Hello!")
    await ctx.context.stream_widget(message_widget)
```

## Stream widget updates while text streams

To update a widget as text arrives, yield successive snapshots from an
async generator. Turnspan [compares each pair](../api/turnspan/widget_stream.md)
and streams the differences.

A `Text` or `Markdown` component with a unique `id` can stream appended text.
Layout and property changes replace the widget client-side.

```python
from collections.abc import AsyncGenerator

from agents import RunContextWrapper, Runner, function_tool
from turnspan.agents import AgentContext
from turnspan.widget_models import WidgetRoot


@function_tool
async def draft_message_to_harry(ctx: RunContextWrapper[AgentContext]):
    async def widget_generator() -> AsyncGenerator[WidgetRoot, None]:
        # message_generator is an Agents SDK Agent configured to draft messages.
        message_result = Runner.run_streamed(
            message_generator, "Draft a message to Harry."
        )
        message = ""
        try:
            async for event in message_result.stream_events():
                if (
                    event.type == "raw_response_event"
                    and event.data.type == "response.output_text.delta"
                ):
                    message += event.data.delta
                    yield build_message_widget(
                        user_name="Harry Potter",
                        message=message,
                    )
        finally:
            if not message_result.is_complete:
                message_result.cancel()

        # Final render after streaming completes.
        yield build_message_widget(
            user_name="Harry Potter",
            message=message,
        )

    await ctx.context.stream_widget(widget_generator())
```

The inner generator collects the streamed text events and rebuilds the widget
with the latest message so the UI updates incrementally.

## Handle widget actions

Actions let widget interactions trigger server or client logic without posting a chat message.

### Define actions in your widget

Set `onClickAction` on a button in ChatKit Studio. The `type` identifies the
handler. The optional `payload` carries arguments.

```jsx
<Button
  label="Send message"
  onClickAction={{
    type: "send_message",
    payload: { text: "Ping support" },
  }}
/>
```

### Choose client vs server handling

Actions are handled on the server by default. Turnspan routes a streaming
action to the handler registered for its name in `stream_actions`. Set
`handler: "client"` in the action to route it to your frontend’s
`widgets.onAction`. Use the server to update thread state or stream widgets.
Use the client for immediate UI work or a follow-up `sendCustomAction` after
local logic completes.

The following button sends its action to the browser.

```jsx
<Button
  label="Send message"
  onClickAction={{
    type: "send_message",
    handler: "client",
    payload: { text: "Ping support" },
  }}
/>
```

### Handle actions on the server

Register the action name in `stream_actions` when creating the server. The
handler receives a `Turn` whose `WidgetActionTurn` input carries the incoming
action and the triggering widget when one is available. Use `turn.id` for
direct store writes.
The turn uses the same completion and cancellation hooks as a user message.
This example streams app output. To request a model response, use an
[async handler that returns `RunAgent`](../concepts/actions.md#hand-off-to-the-agent).

```python
from collections.abc import AsyncIterator

from turnspan.errors import CustomStreamError
from turnspan.server import Server
from turnspan.turns import ActionResult, ShowWidget, Turn, WidgetActionTurn


async def send_message(turn: Turn[RequestContext]) -> AsyncIterator[ActionResult]:
    if not isinstance(turn.input, WidgetActionTurn):
        return
    payload = turn.input.action.payload
    if not isinstance(payload, dict) or not isinstance(
        text := payload.get("text"), str
    ):
        raise CustomStreamError("Expected a text message.")
    await send_to_chat(text, turn.context)

    yield ShowWidget(build_message_widget(user_name="Support", message=text))


server = Server(agent, store=store, stream_actions={"send_message": send_message})
```

Provide `send_to_chat` in your app. Authorize the destination using
`turn.context` and guard against duplicate submissions. A failure to save
the resulting widget can occur after the message was sent. Only put
visitor-safe instructions in [`CustomStreamError`](../api/turnspan/errors.md#choose-what-visitors-can-see).

For a single edit or preview that keeps the current response running, use a
[synchronous action](../concepts/actions.md#sync-server-handled-actions).

### Handle actions on the client

Provide `widgets.onAction` when creating ChatKit on the client. Use
`sendCustomAction()` to follow local work with a server action. In this
example `saveProfile` is an app helper that validates the submitted fields
and returns a JSON object. [ChatKit.js widget options](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/widgetsoption/)

```ts
const chatkit = useChatKit({
  // ...
  widgets: {
    onAction: async (action, widgetItem) => {
      if (action.type === "save_profile") {
        const result = await saveProfile(action.payload ?? {});

        // Optionally invoke a server action after client-side work completes.
        await chatkit.sendCustomAction(
          {
            type: "save_profile_complete",
            payload: result,
          },
          widgetItem.id,
        );
      }
    },
  },
});
```

On the server, register a handler for `save_profile_complete` in
`stream_actions` to stream refreshed widgets or messages. Use the
authenticated `turn.context` for the visitor's identity.

### Control loading behavior

Use `loadingBehavior` to control how actions trigger different loading states in a widget.

```jsx
<Button
  label="Send message"
  onClickAction={{
    type: "send_message",
    payload: { text: "Ping support" },
    loadingBehavior: "container",
  }}
/>
```

| Value       | Behavior                                                                                                                        |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `auto`      | The action will adapt to how it’s being used. (_default_)                                                                      |
| `self`      | The action triggers loading state on the widget node that the action was bound to.                                             |
| `container` | The action triggers loading state on the entire widget container. This causes the widget to fade out slightly and become inert. |
| `none`      | No loading state                                                                                                               |

The default `auto` behavior depends on the action's location.

- `Button.onClickAction` → `self`
- `Select.onChangeAction` → `none`
- `Card.confirm.action` → `container`

## Create custom forms with widgets

Use a widget `Form` when an action handler needs the submitted fields.
For a question whose answer should resume the agent, use [structured
input](accept-rich-user-input.md#structured-input-ask-for-specific-answers).

A widget `Form` includes the current field values in actions triggered
inside it. The handler reads them by field `name` in the action payload.

- `<Select name="title" />` → `action.payload["title"]`
- `<Select name="todo.title" />` → `action.payload["todo"]["title"]`

```jsx
<Form
  direction="col"
  onSubmitAction={{
    type: "update_todo",
    payload: { id: todo.id },
  }}
>
  <Title value="Edit Todo" />
  <Text value="Title" color="secondary" size="sm" />
  <Text
    value={todo.title}
    editable={{ name: "title", required: true }}
  />
  <Text value="Description" color="secondary" size="sm" />
  <Text
    value={todo.description}
    editable={{ name: "description" }}
  />
  <Button label="Save" submit />
</Form>
```

In the handler registered as `update_todo`, validate the form values from
the action payload. Update the todo for the authenticated user, then yield
`ReplaceWidget` with the sender and the updated widget.

```python
from collections.abc import AsyncIterator

from turnspan.errors import CustomStreamError
from turnspan.turns import ActionResult, ReplaceWidget, Turn, WidgetActionTurn


async def update_todo_action(
    turn: Turn[RequestContext],
) -> AsyncIterator[ActionResult]:
    if not isinstance(turn.input, WidgetActionTurn):
        return
    payload, sender = turn.input.action.payload, turn.input.sender
    if sender is None or not isinstance(payload, dict):
        raise CustomStreamError("Expected a todo form.")

    todo_id = payload.get("id")
    title = payload.get("title")
    description = payload.get("description", "")
    if (
        not isinstance(todo_id, str)
        or not isinstance(title, str)
        or not title.strip()
        or not isinstance(description, str)
    ):
        raise CustomStreamError("Expected a todo ID, title, and description.")

    todo = await update_todo(todo_id, title, description, turn.context)
    yield ReplaceWidget(sender, build_todo_widget(todo))
```

`build_todo_widget` can return a builder or a `WidgetRoot`. Turnspan checks
the sender's saved revision when applying the replacement. The app owns
concurrency checks for the separate todo write.

### Validation

`Form` uses native form validation. It checks `required` and `pattern` on
configured fields and blocks submission when a field is invalid.

For custom validation or inline errors, open an application form from a
client-side action and submit its result with `sendCustomAction`. Validate the
submitted payload on the server.

### Treating `Card` as a `Form`

You can pass `asForm=True` to `Card` and it will behave as a `Form`, running
validation and passing collected fields to the Card’s `confirm` action.

### Payload key collisions

Give form fields names distinct from keys already in the action payload.
