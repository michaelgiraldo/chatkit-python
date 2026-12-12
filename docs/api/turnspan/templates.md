# Widget templates

Install the `templates` extra to load trusted `.widget` files. Call
`WidgetTemplate.from_file(path)` with a version `1.0` export, then pass a
dictionary or Pydantic model to `build`. Turnspan renders the Jinja template
and validates the resulting [widget tree](widget_models.md). Your app is
responsible for validating the input data. See the
[template example](../../guides/build-interactive-responses-with-widgets.md#build-widgets-with-widgettemplate).

::: turnspan.templates
