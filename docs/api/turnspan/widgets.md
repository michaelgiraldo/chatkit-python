# Widget builders

Use `Card` and `ListView` to build [widget roots](widget_models.md#turnspan.widget_models.WidgetRoot),
and compose them with children such as `Text` and `Button`.
Builders reject unknown properties. Supply a component object for each child.
For a complete raw JSON tree, construct a `WidgetRoot` explicitly.
See the [widget guide](../../guides/build-interactive-responses-with-widgets.md)
for a complete example that streams a widget and handles an action.

::: turnspan.widgets
    options:
      members:
        - Card
        - ListView
        - ListViewItem
        - Text
        - Button
