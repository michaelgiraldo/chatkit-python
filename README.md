# Turnspan for ChatKit

<!-- --8<-- [start:intro] -->
Turnspan is a Python server for apps built with
[OpenAI ChatKit](https://openai.github.io/chatkit-js/#overview). It streams
replies and interactive widgets such as cards and forms, handles the actions
visitors take in them, and saves conversations. You run the server and supply
your app’s authentication and business logic. Turnspan is a maintained fork of
[OpenAI’s ChatKit Python SDK](https://github.com/openai/chatkit-python).
<!-- --8<-- [end:intro] -->

## Try the demo

Install `uv` and `make`, then run `make demo` from the root of this checkout.
Open [the demo](http://127.0.0.1:8000/) to send a message, click a widget button,
and reopen the saved conversation. The demo needs no model API key.

## Install Turnspan in an app

Get the verified wheel and its install command from the
[latest release](https://github.com/michaelgiraldo/chatkit-python/releases/latest).
The [published manual](https://michaelgiraldo.github.io/chatkit-python/) covers
the stable build. To use the source in this checkout, follow the
[development install](docs/index.md#install-from-this-checkout).

- [Upgrade from Turnspan 15 to this checkout](docs/migrations/15-to-16.md).
- [Work on Turnspan](CONTRIBUTING.md) and preview this checkout’s API reference.

[Apache License 2.0](LICENSE)
