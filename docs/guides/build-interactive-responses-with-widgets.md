# Build interactive responses with widgets

Use widgets to turn assistant responses into rich, interactive UIs. Design widgets visually, hydrate them with data on the server, stream them into the conversation, and wire actions and forms so users can click, edit, and submit without writing long free-text prompts.

This guide covers:

- Designing and loading widget templates
- Streaming widgets from `respond` and from tools
- Handling widget actions on the server and client
- Building editable forms with widgets

## Design widgets in ChatKit Studio

Use <https://widgets.chatkit.studio> to visually design cards, lists, forms, charts, and other widget components. Populate the **Data** panel with sample values to preview how the widget renders with real inputs.

When the layout and bindings look correct, click **Export** to download the generated `.widget` file. Commit this file alongside the server code that builds and renders the widget.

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

from chatkit.templates import WidgetTemplate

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
`WidgetRoot`. Use it for `Basic` entity preview templates as well.

## Build widgets in Python

Use named builders for editor completion and field validation when writing
widgets in code. Builders reject unknown properties and require component
objects for their children. `stream_widget` accepts a `Card` or `ListView` directly. Call
`.build()` to get the `WidgetRoot` for a manually constructed `WidgetItem` or
root replacement event. A child builder such as `Text` also provides `.build()`
for manually constructed component replacement events.

```python
from chatkit.widgets import Card, Text

widget = Card(children=[Text(value="Your order is ready.")]).build()
```

For a widget tree supplied as JSON, use `WidgetRoot.model_validate(data)`.
To insert a raw child in a builder that accepts arbitrary components, first
construct it with `WidgetComponent.model_validate(data)`. These canonical
models preserve extension properties and explicit JSON nulls.

## Stream widgets from `respond`

Use `stream_widget` to emit a one-off widget or stream updates from an async
generator. Add this method to your server subclass using your app's
`RequestContext` type.

```python
from collections.abc import AsyncIterator
from contextlib import aclosing

from chatkit.turns import Turn
from chatkit.events import ThreadStreamEvent
from chatkit.widget_stream import stream_widget


async def respond(self, turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
    user_name = "Harry Potter"
    message = "Yer a wizard, Harry"
    message_widget = build_message_widget(user_name=user_name, message=message)
    async with aclosing(
        stream_widget(
            turn.thread,
            message_widget,
            copy_text=f"Message to {user_name}: {message}",
            generate_id=lambda item_type: self.store.generate_item_id(
                item_type, turn.thread, turn.context
            ),
        )
    ) as events:
        async for event in events:
            yield event
```

To stream gradual updates, yield successive widget states from an async
generator. `stream_widget` emits updates for each change. A producer that
yields zero states produces no widget. Use `aclosing` when forwarding events
so a disconnect also closes the widget producer.

## Stream widgets from tools

Tools can enqueue widgets via `AgentContext.stream_widget`; `stream_agent_response` forwards them to the client.

```python
from agents import RunContextWrapper, function_tool
from chatkit.agents import AgentContext


@function_tool(description_override="Display a sample widget to the user.")
async def sample_widget(ctx: RunContextWrapper[AgentContext]):
    message_widget = build_message_widget(user_name="Harry Potter", message="Hello!")
    await ctx.context.stream_widget(message_widget)
```

## Stream widget updates while text streams

The examples above return a fully completed static widget. You can also stream an updating widget by yielding new versions of the widget from a generator function. The ChatKit framework will send updates for the parts of the widget that have changed.

A `Text` or `Markdown` component with a unique `id` can stream appended text.
Layout and property changes replace the widget client-side.

```python
from collections.abc import AsyncGenerator

from agents import RunContextWrapper, Runner, function_tool
from chatkit.agents import AgentContext
from chatkit.widget_models import WidgetRoot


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

The inner generator collects the streamed text events and rebuilds the widget with the latest message so the UI updates incrementally.

## Handle widget actions

Actions let widget interactions trigger server or client logic without posting a chat message.

### Define actions in your widget

Configure actions as part of the widget definition while you design it in <https://widgets.chatkit.studio>. Add an action to any action-capable component such as `Button.onClickAction`; explore supported components on the components page.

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

Actions are handled on the server by default. An enabled server receives a
streaming action in `respond` as a `WidgetActionTurn`. Set `handler: "client"`
in the action to route it to your frontend’s `widgets.onAction`. Use the server
to update thread state or stream widgets. Use the client for immediate UI work
or a follow-up `sendCustomAction` after local logic completes.

Example widget definition with a client action handler:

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

Pass `streaming_actions=True` when creating the server and add a
`WidgetActionTurn` branch to `respond`. The input includes the incoming action
and the triggering widget when one is available. Use `turn.id` for direct
store writes. The turn uses the same completion and cancellation hooks as
a user message.

```python
from contextlib import aclosing
from datetime import UTC, datetime

from chatkit.errors import CustomStreamError
from chatkit.models import HiddenContextItem
from chatkit.server import ChatKitServer
from chatkit.turns import Turn, WidgetActionTurn
from chatkit.widget_stream import stream_widget


class MyChatKitServer(ChatKitServer[RequestContext]):
    async def respond(self, turn: Turn[RequestContext]):
        if (
            isinstance(turn.input, WidgetActionTurn)
            and turn.input.action.type == "send_message"
        ):
            thread, context = turn.thread, turn.context
            payload = turn.input.action.payload
            if not isinstance(payload, dict) or not isinstance(
                text := payload.get("text"), str
            ):
                raise CustomStreamError("Expected a text message.")
            await send_to_chat(text)

            # Record the user action so the model can see it on the next turn.
            hidden = HiddenContextItem(
                id=self.store.generate_item_id("message", thread, context),
                thread_id=thread.id,
                created_at=datetime.now(UTC),
                content=f"User sent message: {text}",
            )
            await self.store.add_thread_item(
                thread.id, hidden, context, turn_id=turn.id
            )

            # Stream an updated widget back to the client.
            updated_widget = build_message_widget(user_name="Support", message=text)
            async with aclosing(
                stream_widget(
                    thread,
                    updated_widget,
                    generate_id=lambda item_type: self.store.generate_item_id(
                        item_type, thread, context
                    ),
                )
            ) as events:
                async for event in events:
                    yield event
```

Treat action payloads as untrusted input from the client.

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

On the server, handle the `save_profile_complete` action in the
`WidgetActionTurn` branch of `respond` to stream refreshed widgets or messages.
Use the authenticated `turn.context` for the visitor's identity.

### Control loading behavior

Use `loadingBehavior` to control how actions trigger different loading states in a widget.

```jsx
<Button
  label="Send message"
  onClickAction={{
    type: "send_message",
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

Generally, we recommend using `auto`, which is the default. `auto` triggers loading states based on where the action is bound, for example:

- `Button.onClickAction` → `self`
- `Select.onChangeAction` → `none`
- `Card.confirm.action` → `container`

## Create custom forms with widgets

Wrap widgets that collect user input in a `Form` to have their values automatically injected into every action triggered inside that form. The form values arrive in the action payload, keyed by each field’s `name`.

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

In the server's `WidgetActionTurn` branch, read and validate the form values
from the action payload. Use an app helper to update the todo for the
authenticated user, then build its updated widget and yield a replacement event.

```python
from collections.abc import AsyncIterator

from chatkit.errors import CustomStreamError
from chatkit.events import ThreadItemReplacedEvent, ThreadStreamEvent
from chatkit.server import ChatKitServer
from chatkit.turns import Turn, WidgetActionTurn


class MyChatKitServer(ChatKitServer[RequestContext]):
    async def respond(
        self, turn: Turn[RequestContext]
    ) -> AsyncIterator[ThreadStreamEvent]:
        if (
            not isinstance(turn.input, WidgetActionTurn)
            or turn.input.action.type != "update_todo"
        ):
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
        yield ThreadItemReplacedEvent(
            item=sender.model_copy(update={"widget": build_todo_widget(todo)})
        )
```

`build_todo_widget` should return a built `WidgetRoot`.

### Validation

`Form` uses basic native form validation; it enforces `required` and `pattern` on configured fields and blocks submission when any field is invalid.

For custom validation or inline errors, open an application form from a
client-side action and submit its result with `sendCustomAction`. Validate the
submitted payload on the server.

### Treating `Card` as a `Form`

You can pass `asForm=True` to `Card` and it will behave as a `Form`, running validation and passing collected fields to the Card’s `confirm` action.

### Payload key collisions

Give form fields names distinct from keys already in the action payload.


