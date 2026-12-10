# Widget builders

Build a `Card` from child components such as `Text` and `Button`. For a list,
give `ListView` a sequence of `ListViewItem` rows. The builders check field
names and child types. Call `.build()` to get the
[`WidgetRoot`](widget_models.md#turnspan.widget_models.WidgetRoot) used for
streaming and storage.

For an existing JSON layout, call `WidgetRoot.model_validate(layout)`.
It accepts `Card`, `ListView`, and `Basic` roots. Building in Python and passing
JSON trees both work with the base package. Install the `templates` extra to
load an exported `.widget` file with
[`WidgetTemplate`](templates.md#turnspan.templates.WidgetTemplate).
See the [widget guide](../../guides/build-interactive-responses-with-widgets.md)
to stream a card and handle a button click.

::: turnspan.widgets
    options:
      members:
        - Card
        - ListView
        - ListViewItem
        - Text
        - Button
        - Form
        - Input
        - Chart
