# Widgets

Widgets are structured UI elements the assistant can stream into the conversation. They let you render forms, cards, lists, or other interactive components instead of plain text.

## Representation and delivery

Here’s how a widget is represented from design time through runtime streaming.

| Stage | What it contains |
| --- | --- |
| Working definition | [Widget UI language](#widget-ui-language) plus a schema (Zod/JSON) and example data you author in <https://widgets.chatkit.studio>. |
| Published definition | The exported [`.widget` file](#widget-files) bundling the layout, schema, and sample data. |
| Server runtime (definition only) | [`WidgetTemplate`](../api/turnspan/templates.md#turnspan.templates.WidgetTemplate) instance loaded from the `.widget` file using the `templates` extra. |
| Server runtime (hydrated) | A [`WidgetRoot`](../api/turnspan/widget_models.md#turnspan.widget_models.WidgetRoot) built from a template or from typed Python builders. |
| Streamed and saved | The same widget tree is serialized to JSON in streamed and stored [`WidgetItem`](../api/turnspan/models.md#turnspan.models.WidgetItem) records. Reload uses that tree directly and preserves nested properties, including client extension fields. |
| Rendered by the client | ChatKit.js deserializes the JSON into typed widget objects (for example, [`Card`](https://openai.github.io/chatkit-js/api/openai/chatkit-react/namespaces/widgets/type-aliases/card/) or [`ListView`](https://openai.github.io/chatkit-js/api/openai/chatkit/namespaces/widgets/type-aliases/listview/)) and renders them; entity previews use [`BasicRoot`](https://openai.github.io/chatkit-js/api/openai/chatkit-react/namespaces/widgets/type-aliases/basicroot/) in the `preview` field returned by [`entities.onRequestPreview`](#entity-previews). |

The agent receives data from a widget through an explicit interaction. A tool can return the value it displayed, or a widget action can yield `RunAgent(text)` with the authorized selection. Rendering a widget alone adds it to the browser transcript. [Model memory](model-memory.md)


## Widget UI language

Widget layouts use a strict, simplified JSX dialect that only allows specific components and props. Explore the available components and their props in <https://widgets.chatkit.studio/components> to see what the renderer supports.

### Containers

Every widget needs a root container. For self-contained content such as a
summary, confirmation, or form, use `<Card>`. For a set of options such as
restaurants or files, use `<ListView>`.

- `<Card>`: Simple card with a light border and plain background; supports confirm and cancel actions.
- `<ListView>` can be the root of a widget or sit inside a `<Card>`. Its direct children are `<ListViewItem>` rows, with layout and interaction props such as `children`, `gap`, `align`, and `onClickAction`.
- `<Basic>`: Minimal container for entity previews and for thread items in
  ChatKit.js `@openai/chatkit`
  [1.7.0 or later](https://github.com/openai/chatkit-js/releases/tag/@openai%2Fchatkit@1.7.0).
  Load it from an exported template or construct a `WidgetRoot` with
  `type="Basic"` in Python.

## .widget files

Exported `.widget` files are JSON blobs that include the widget template, the expected data schema, and supporting metadata. You can load them server-side and render widgets dynamically with `WidgetTemplate`; see [Build widgets with `WidgetTemplate`](../guides/build-interactive-responses-with-widgets.md#build-widgets-with-widgettemplate) for examples.

## WidgetItem

[`WidgetItem`](../api/turnspan/models.md#turnspan.models.WidgetItem) represents a widget rendered as a [thread item](threads.md#what-are-thread-items) in the chat UI. In addition to a reference to the widget instance, it contains a `copy_text` field that represents the text value copied to the clipboard when the user clicks the copy button below the response.

## Entity previews

Return `{preview: widget}` from the browser callback, where `widget` is a
[`BasicRoot`](https://openai.github.io/chatkit-js/api/openai/chatkit-react/namespaces/widgets/type-aliases/basicroot/).
On the server, build a `Basic` template using `WidgetTemplate.build()` and
provide its JSON to the browser. Return `{preview: null}` when the entity has
no preview. [ChatKit.js preview callback](https://openai.github.io/chatkit-js/api/openai/chatkit-react/type-aliases/entitiesoption/#onrequestpreview)


## When to use

- Collect structured input (forms) or present rich results (tables, cards, charts) that text alone cannot convey.
- Present the user with multiple choice options.
- Pair with actions to let users submit selections, confirm steps, or trigger server-side work.
- Mix with text to provide explanation plus an interactive control.

## Related guides

- [Build interactive responses with widgets](../guides/build-interactive-responses-with-widgets.md)
