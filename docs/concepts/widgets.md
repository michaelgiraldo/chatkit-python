# Widgets

A widget is a card, list, form, or other interactive layout in a ChatKit
conversation. Turnspan sends a JSON tree and the ChatKit web component renders
it. A widget can also supply an [entity preview](#entity-previews).

## Representation and delivery

Choose a way to build the same [`WidgetRoot`](../api/turnspan/widget_models.md).

| Starting point | What to call | What Turnspan checks |
| --- | --- | --- |
| Python code | [`Card` or `ListView`](../api/turnspan/widgets.md), then `.build()` | Builder field names and child types |
| Existing JSON object | `WidgetRoot.model_validate(layout)` | Root type, tree structure, and JSON properties |
| Exported [`.widget` file](#widget-files) | [`WidgetTemplate.from_file(path).build(data)`](../api/turnspan/templates.md) | Template version, input schema when present and rendered tree |

Only exported templates require the `templates` extra. Turnspan preserves
extension properties in JSON trees. Check your layout in the frontend to
confirm that the installed ChatKit version renders those properties.

## Widget UI language

[ChatKit Studio](https://widgets.chatkit.studio) uses a JSX dialect for
widget layouts. See the [component catalog](https://widgets.chatkit.studio/components)
for available properties.

### Containers

- Use a [`Card`](https://openai.github.io/chatkit-js/api/openai/chatkit-react/namespaces/widgets/type-aliases/card/)
  for a summary, a form, or a confirmation.
- Use a [`ListView`](https://openai.github.io/chatkit-js/api/openai/chatkit/namespaces/widgets/type-aliases/listview/)
  for a collection of `ListViewItem` rows.
- Use `Basic` for entity previews. ChatKit.js
  [1.7.0](https://github.com/openai/chatkit-js/releases/tag/@openai%2Fchatkit@1.7.0)
  added support for `Basic` in threads. Load a template or pass
  `type="Basic"` to `WidgetRoot`.

## .widget files

Turnspan checks the data you supply against the export’s `jsonSchema`
when present. Sample data is never substituted for missing values.
Load only trusted templates and enforce app-specific rules separately.
See [Build widgets with `WidgetTemplate`](../guides/build-interactive-responses-with-widgets.md#build-widgets-with-widgettemplate).

## WidgetItem

Turnspan saves the completed tree in a
[`WidgetItem`](../api/turnspan/models.md#widgets) for the browser to reload.
The optional `copy_text` field supplies text for the copy button.

The agent learns about a selection when a tool returns it or an authorized
[widget action](actions.md#widget-actions) returns `RunAgent(text)`. Displaying
a widget alone leaves [model memory](model-memory.md) unchanged.

## Entity previews

Return `{preview: widget}` from
[`entities.onRequestPreview`](https://openai.github.io/chatkit-js/api/openai/chatkit-react/type-aliases/entitiesoption/#onrequestpreview),
where `widget` is a
[`BasicRoot`](https://openai.github.io/chatkit-js/api/openai/chatkit-react/namespaces/widgets/type-aliases/basicroot/).
For a server-built preview, provide the JSON of a `Basic` widget to that
callback. Return `{preview: null}` when the entity has no preview.

## Related guides

- [Build interactive responses with widgets](../guides/build-interactive-responses-with-widgets.md)
- [Add annotations in assistant messages](../guides/add-annotations.md)
