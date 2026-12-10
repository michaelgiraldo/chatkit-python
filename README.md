# Turnspan for ChatKit

<!-- --8<-- [start:intro] -->
Turnspan is a Python server for apps built with
[OpenAI ChatKit](https://openai.github.io/chatkit-js/#overview). It streams
replies and interactive widgets such as cards and forms, handles the actions
visitors take in them, and saves conversations. You run the server and supply
your app’s authentication and business logic. Turnspan is a maintained fork of
[OpenAI’s ChatKit Python SDK](https://github.com/openai/chatkit-python).
<!-- --8<-- [end:intro] -->

Send a message, click a widget button, and reopen the saved conversation in
[the local demo](https://michaelgiraldo.github.io/chatkit-python/quickstart/).
The demo needs no model API key.

## Install Turnspan in an app

<!-- --8<-- [start:stable-install] -->
<!-- BEGIN GENERATED STABLE INSTALL -->

[Turnspan 14](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.6%2Bturnspan.14)
is the latest stable release (`openai-chatkit 1.6.6+turnspan.14`). Install
the verified wheel in your app's Python environment.

```sh
python -m pip install 'openai-chatkit[agents,fastapi,sqlite] @ https://github.com/michaelgiraldo/chatkit-python/releases/download/v1.6.6%2Bturnspan.14/openai_chatkit-1.6.6%2Bturnspan.14-py3-none-any.whl#sha256=306207ec9124018b391bf6c9c79988c992b70fb62ebcb3cf26a32127dfcc2e95'
```

The names in brackets select optional integrations.
`agents` adds the OpenAI Agents SDK for model replies and tool calls.
`fastapi` helps your FastAPI app receive ChatKit requests and stream replies.
`sqlite` adds the option to save conversations in a local database file.
Add `templates` inside the brackets to load `.widget` designs exported from the
[ChatKit Widget Builder](https://widgets.chatkit.studio/).

<!-- END GENERATED STABLE INSTALL -->
<!-- --8<-- [end:stable-install] -->

## Where to go next

- [Read the stable manual](https://michaelgiraldo.github.io/chatkit-python/) for integration guides and the API for the published wheel.
- [Upgrade an existing app](https://michaelgiraldo.github.io/chatkit-python/release/) for changes between published versions.
- [Work on Turnspan](CONTRIBUTING.md) to run tests, debug a turn, or preview this checkout’s documentation with `make serve-docs`.

For the Turnspan 15 changes in this checkout, see the
[guide to upgrading from Turnspan 14](docs/migrations/14-to-15.md).

[Apache License 2.0](LICENSE)
