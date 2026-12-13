<a name="turnspan-for-chatkit"></a>

# <img src="docs/assets/brand/favicon.svg" width="30" height="30" alt=""> Turnspan

<!-- --8<-- [start:intro] -->
Turnspan is a self-hosted Python server for apps built with
[OpenAI ChatKit](https://openai.github.io/chatkit-js/#overview). It runs your
agent, streams replies and interactive widgets, handles actions such as form
submissions, and saves conversations.

Your app supplies authentication, authorization, and business logic.
Turnspan is an independently maintained fork of
[OpenAI’s ChatKit Python SDK](https://github.com/openai/chatkit-python).
<!-- --8<-- [end:intro] -->

## Try it locally

If you have an existing `chatkit-demo.db`, [back it up before trying the
demo](docs/migrations/15-to-16.md#upgrade-a-sqlite-database). The first
valid ChatKit request can upgrade its schema.

With `uv` and `make` installed, run `make demo` from the repository root.
Open [the demo](http://127.0.0.1:8000/), send `widget`, and click **Save demo
state**. The scripted agent needs no API key. Your browser needs network
access to load the ChatKit web component.

## Choose your version

- **Published release** — Install the verified wheel with the command in the
  [release notes](https://github.com/michaelgiraldo/chatkit-python/releases/latest).
  The [published manual](https://michaelgiraldo.github.io/chatkit-python/)
  identifies the version it covers.
- **This checkout** — Follow the [development install](docs/index.md#install-from-this-checkout)
  or [quickstart](docs/quickstart.md). If you have a Turnspan 15 database,
  [read the migration guide](docs/migrations/15-to-16.md) before opening it.

[Work on Turnspan](CONTRIBUTING.md) · [Changelog](docs/release.md) ·
[Apache License 2.0](LICENSE)
