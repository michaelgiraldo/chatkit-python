# Widget templates

Install the `templates` extra to load trusted `.widget` files. Call
`WidgetTemplate.from_file(path)` with a version `1.0` export, then pass a
dictionary or Pydantic model to `build`. Turnspan serializes models in JSON
mode. When the export includes `jsonSchema`, Turnspan checks the schema at
load time and validates each input before rendering. Use Draft 2020-12
and self-contained references. Missing references cannot trigger downloads.

The template must be Jinja source text. Turnspan compiles it in an
[immutable sandbox](https://jinja.palletsprojects.com/en/stable/sandbox/)
and validates the rendered [widget tree](widget_models.md). The sandbox
cannot enforce resource limits or decide which URLs and actions your app
allows. Keep template sources under application control, pass plain data
and check business rules separately. See the
[template example](../../guides/build-interactive-responses-with-widgets.md#build-widgets-with-widgettemplate).

::: turnspan.templates
