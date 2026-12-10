# Turnspan for ChatKit

<!-- --8<-- [start:intro] -->
Turnspan is a maintained fork of [OpenAI's ChatKit Python SDK](https://github.com/openai/chatkit-python)
for apps that use the official ChatKit browser with their own Python backend.
Your app authenticates the user and defines how to respond. Turnspan handles
the browser protocol, streams replies, and saves conversations through your
store.
<!-- --8<-- [end:intro] -->

## Install Turnspan in an app

<!-- --8<-- [start:stable-install] -->
<!-- BEGIN GENERATED STABLE INSTALL -->

[Turnspan 14](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.6%2Bturnspan.14)
is the latest stable release (`openai-chatkit 1.6.6+turnspan.14`). Install
the verified wheel in your app's Python environment.

```sh
python -m pip install 'openai-chatkit[agents,fastapi,sqlite] @ https://github.com/michaelgiraldo/chatkit-python/releases/download/v1.6.6%2Bturnspan.14/openai_chatkit-1.6.6%2Bturnspan.14-py3-none-any.whl#sha256=306207ec9124018b391bf6c9c79988c992b70fb62ebcb3cf26a32127dfcc2e95'
```

Omit `[agents,fastapi,sqlite]` for the core server alone. Add `templates` to the
extras if your app loads `.widget` files. See the
[source docs at the release commit](https://github.com/michaelgiraldo/chatkit-python/tree/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs)
for the matching Python and storage contracts.

<!-- END GENERATED STABLE INSTALL -->

Moving an app from Turnspan 13 to the stable wheel? Use the
[Turnspan 14 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/release.md#upgrading-from-turnspan-13)
for the changes to message checks and saved approvals.
<!-- --8<-- [end:stable-install] -->

## Try the Turnspan 15 candidate

This checkout runs an Agents SDK 0.27 agent behind the same ChatKit browser.
A follow-up can use an earlier tool result even if the visitor only saw
“Saved.” Turnspan stores the agent’s history separately from the visible
transcript and restores the appropriate history when a visitor retries a message.

Turnspan 15 requires Python 3.14 or newer. Its Python entry point is
`turnspan.Server(agent, store=store)`. If you have a Turnspan 14 app, start
with the [14 to 15 migration guide](docs/release.md#upgrading-from-turnspan-14)
before opening an existing database with the candidate.

### Try the demo

From the root of this checkout, with `uv` and `make` installed, start the server.

```sh
make demo
```

Open [the local demo](http://127.0.0.1:8000/). Send `remember`, reload the
page, reopen the thread, and send `recall`. The demo uses a scripted model
and needs no model API key. The [quickstart](docs/quickstart.md) also shows
how to connect a live model.

### Install a development checkout

In your app’s Python environment, install from the root of this checkout.

```sh
python -m pip install '.[fastapi,sqlite]'
```

The OpenAI Python and Agents SDKs are included in the base package. Choose
`fastapi` for HTTP, `sqlite` for the packaged store, and `templates` for
exported `.widget` files.

## Documentation

| What you want to do | Where to start |
| --- | --- |
| Connect an agent, store, and browser endpoint | [Server integration guide](docs/guides/respond-to-user-message.md) |
| Understand follow-ups, approvals, and retries | [Model memory](docs/concepts/model-memory.md) |
| Diagnose a failed turn | [Production diagnostics and recovery](docs/guides/prepare-your-app-for-production.md#monitor-your-chatkit-endpoint) |
| Look up a Python entry point | [API reference](docs/api/turnspan/index.md) |
| Upgrade an older app | [Release notes and migration guides](docs/release.md) |

These links follow this checkout. The [rendered documentation](https://michaelgiraldo.github.io/chatkit-python/)
follows `main`. Each [published release](https://github.com/michaelgiraldo/chatkit-python/releases)
links to the source for that version.

## Develop Turnspan

Start with `make sync` to install the locked environment and `make check`
to run formatting checks, lint, Pyright, tests, and the strict docs build.

| To check | Run |
| --- | --- |
| One failing case | `make test TESTS='tests/test_fastapi.py -k missing_thread'` |
| The minimum supported SDK versions | `make sdk-min-check` |
| A specific SDK version | `make sdk-check OPENAI_VERSION=3.57.0` |
| Imports, types, and extras in an installed wheel | `make wheel-check` |
| The working tree as an installed app on Python 3.14 and 3.15 | `make candidate-check` |
| The official ChatKit browser against the working tree | `make browser-install` once, then `make browser-check` |
| The release wheel built from the exact committed `HEAD` | `make browser-install` once, then `make release-check` |
| Documentation during editing | `make serve-docs` to preview, `make docs-check` to build |

For `sdk-check`, set `OPENAI_VERSION`, `AGENTS_VERSION`, or both. An omitted
SDK uses its locked version. Add `FULL=1` to run the full suite for that
pair. The [free-threaded Python workflow](.github/workflows/free-threaded.yml)
runs the suite on CPython 3.14t when you select `run_canary` and checks that
the GIL stays disabled.

The [local candidate guide](docs/guides/pin-the-fork.md) covers testing
your own app. Follow the [release process](docs/release.md#verify-and-publish-a-release)
to publish a verified wheel and update the stable install command.
When adding a public module, update the API navigation in [zensical.toml](zensical.toml).

### Where to start a fix

| Symptom | Implementation | Regression tests |
| --- | --- | --- |
| A disconnect duplicates or loses part of a reply | [Partial items](turnspan/_pending_items.py), [turn execution](turnspan/_turn_execution.py) | [Stream lifecycle](tests/test_stream_lifecycle.py), [HTTP disconnect](tests/test_http_disconnect.py) |
| Reopening a thread exposes private items or skips a page | [Browser output](turnspan/_browser_output.py), [requests](turnspan/server.py) | [Browser history](tests/test_fastapi.py) |
| A follow-up forgets a tool result or a retry uses the discarded reply | [Agent runtime](turnspan/_agent_runtime.py), [model history](turnspan/memory.py) | [Native history](tests/test_native_history.py), [handoffs](tests/test_model_handoffs.py) |
| A citation, image preview, or reply ID is wrong | [Agent output](turnspan/_agent_output.py) | [Output conversion](tests/test_agent_output.py), [SDK streaming](tests/test_openai_sdk_stream.py) |
| A custom store skips or repeats items | [Store contract](turnspan/store.py), [store checks](turnspan/store_checks.py) | [Store regressions](tests/test_store.py) |
| The browser sees an event before its write finishes | [Turn execution](turnspan/_turn_execution.py), [event delivery](turnspan/_turn_events.py) | [Turn outcomes](tests/test_turns.py), [reviewed delivery](tests/test_reviewed_delivery.py) |
| An approval fails after a restart | [Approval checkpoints](turnspan/_agent_checkpoints.py) | [Approval pause and resume](tests/test_agent_approvals.py) |

For a stalled stream, use `python -m asyncio ps PID` and
`python -m asyncio pstree PID` to inspect the server process. Look for
`chatkit-http-send` and `chatkit-http-disconnect` at the HTTP boundary,
`turnspan-turn` and `turnspan-turn-owner` during execution, and
`chatkit-agent-event` and `chatkit-context-event` while reading agent events.
[Python asyncio introspection](https://docs.python.org/3.14/library/asyncio-tools.html)

## License

Turnspan is licensed under the [Apache License 2.0](LICENSE).
