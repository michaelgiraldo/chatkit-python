# Turnspan for ChatKit

<!-- --8<-- [start:start-here] -->
Turnspan is a maintained fork of [OpenAI's ChatKit Python SDK](https://github.com/openai/chatkit-python)
for self-hosted ChatKit applications. It connects the official ChatKit browser
component to a Python backend you control.

This development checkout uses Python 3.14 or newer and Agents SDK 0.27.
Create `turnspan.Server(agent, store=store)` and point your ChatKit browser at
the application's authenticated endpoint. The server persists native model
history and the browser transcript separately. The `fastapi`, `sqlite` and
`templates` extras add HTTP integration, storage and widget file support.

The stable Turnspan 14 wheel below uses the earlier Python API. Use the
matching source docs when installing that wheel.

## Try the demo

With Git, `uv`, and `make` installed, clone the fork and run the demo.
The demo runs the code from your checkout. If you already have the checkout
you want to try, run `make demo` there.

```sh
git clone https://github.com/michaelgiraldo/chatkit-python.git turnspan-demo
cd turnspan-demo
make demo
```

Open [the demo on port 8000](http://127.0.0.1:8000/) and send `hello`.
The demo uses sample replies and runs without a model API key.

## Install Turnspan in an app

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

**Upgrading from Turnspan 13?** Follow the
[Turnspan 14 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/release.md#upgrading-from-turnspan-13)
for pre-save message checks, approval review IDs, and the Agents SDK lockfile.

**Upgrading from Turnspan 12?** Follow the
[Turnspan 13 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/release.md#upgrading-from-turnspan-12)
for server setup, storage, attachments, approvals, widget actions, and
custom HTTP delivery.

**Upgrading from Turnspan 11 to 12?** Follow the
[migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/release.md#upgrading-from-turnspan-11)
for attachment setup, browser callbacks, typed widget actions, and custom
FastAPI streaming.

**Upgrading from Turnspan 10?** Apps using the `agents` extra should refresh
their lockfile for Agents SDK 0.26.2. The release notes explain how to upgrade
workers that resume saved approvals.

**Upgrading from Turnspan 7?** Apps using the `agents` extra need Agents SDK
0.26. Update any 0.25 pin and refresh your app's lockfile. The browser component
and the storage contract are unchanged for this upgrade.

**Coming from Turnspan 6?** Also check your thread store's history queries
and form handling. Apps using Agents SDK tool approvals also need to save
paused runs. The [app migration checklist](https://michaelgiraldo.github.io/chatkit-python/release/#upgrading-an-app-from-turnspan-6)
covers the affected integrations. The ChatKit browser component can stay on
its current version for this upgrade.

## Install a development checkout

Run this from the root of the checkout whose code you want to test. Use its
guides and `docs/release.md` for migration instructions. This command installs
the extras used by the model-backed quickstart.

```sh
python -m pip install '.[fastapi,sqlite]'
```
<!-- --8<-- [end:start-here] -->

## Documentation

The [rendered guides](https://michaelgiraldo.github.io/chatkit-python/) and
[API reference](https://michaelgiraldo.github.io/chatkit-python/api/turnspan/)
follow `main` and may describe unreleased changes.
Use the [release notes](https://github.com/michaelgiraldo/chatkit-python/releases)
and their pinned source links for version-specific instructions.

## Develop Turnspan

Port an app from the stable wheel using the
[Turnspan 14 to 15 migration guide](docs/release.md#upgrading-from-turnspan-14). The
[project scope](docs/index.md#project-scope) explains what the SDK and each
application own.

The fork's `main` branch is the maintained Turnspan branch. Its CI workflow
publishes the rendered documentation after checks pass.

Run `make sync` to install the locked development environment and `make check`
to run formatting, lint, type checks, tests, and the strict docs build. Use
`make test TESTS='tests/test_fastapi.py -k missing_thread'` for a focused run.

To test OpenAI Python 3.57.0 without changing the lockfile, run
`make sdk-check OPENAI_VERSION=3.57.0`. Set `AGENTS_VERSION` to test the
Agents SDK, or supply both versions to try a pair. An omitted SDK uses its
locked version. The command reports the installed versions and runs the
provider integration tests in an isolated environment with synthetic traffic.
Add `FULL=1` to run the entire suite for that version pair.
Run `make sdk-min-check` to test the versions at the lower bounds in
`pyproject.toml`.

When changing modules, imports, or optional dependencies, run `make wheel-check`.
It checks imports and typing against a freshly installed core wheel, then tests the FastAPI, SQLite, and template extras together in another environment.
CI runs the same command.
Run `make candidate-check` to build a wheel from the working tree and exercise
it on Python 3.14 and 3.15. The smoke tests use synthetic provider traffic and
include a signed Uvicorn app backed by SQLite. The check closes a live HTTP
stream and verifies that the app can reload a partial reply or continue after
a cancelled widget action. See the
[local candidate guide](docs/guides/pin-the-fork.md) to test your own app.

Run `make browser-install` once and `make browser-check` to test the demo in
Chromium with the official ChatKit component and a freshly installed wheel.

For release verification, install Chromium with `make browser-install` and run
`make release-check`. It builds from the exact committed `HEAD` and tests that
wheel, including the official ChatKit browser, on Python 3.14 and 3.15. See the
[release process](docs/release.md#verify-and-publish-a-release) for the GitHub
bundle and stable install steps.

To check the locked dependencies and test suite with the GIL disabled, run the
[Free-threaded Python canary](.github/workflows/free-threaded.yml) in Actions
with `run_canary` enabled. It uses CPython 3.14t and checks whether dependencies
enable the GIL during imports or tests.

Run `make serve-docs` to preview the Zensical site and `make docs-check` to
build it into `site/`. Zensical generates the API reference from `turnspan/`.
Add new public modules to the API navigation in [zensical.toml](zensical.toml).

### Where to start a fix

When a stream stalls in a local reproduction, use Python 3.14's
`python -m asyncio ps PID` to list the server process's tasks and
`python -m asyncio pstree PID` to inspect their await chains. Look for
`chatkit-http-send` when inspecting SSE writes, `chatkit-http-disconnect`
for the disconnect listener, `turnspan-turn` for the response producer,
and `turnspan-turn-owner` for checks that the turn still owns the reply.
In Agents SDK streams, `chatkit-agent-event` and `chatkit-context-event`
read the two event sources.
[Python's asyncio introspection guide](https://docs.python.org/3.14/library/asyncio-tools.html)

| Symptom | Code to read first | Regression to run |
| --- | --- | --- |
| A reply is doubled or missing after a disconnect | [Partial-item assembly](turnspan/_pending_items.py) builds the text. [Server cancellation](turnspan/server.py) decides what to save. | [Partial replies](tests/test_stream_lifecycle.py) and [disconnect, reload, and next turn](tests/test_http_disconnect.py) |
| A private item appears in chat or a thread reopens with missing messages | [Browser output](turnspan/_browser_output.py) checks visibility. [Request handling](turnspan/server.py) reads the first page and handles continuation requests. | [Browser history requests](tests/test_fastapi.py), especially `test_browser_reopens_thread_and_continues_from_first_page_cursor` |
| A later question loses a tool result or a retry uses the discarded branch | [Agent runtime](turnspan/_agent_runtime.py) selects the model input. [Model history](turnspan/memory.py) records the replay boundary. | [Native history](tests/test_native_history.py) and [filtered handoffs](tests/test_model_handoffs.py) |
| A provider citation, image preview, or reply ID is wrong | [Agent output conversion](turnspan/_agent_output.py) turns provider events into ChatKit items. | [Output conversion](tests/test_agent_output.py) and [both SDK model paths](tests/test_openai_sdk_stream.py) |
| A custom store skips or repeats items across pages | [ThreadStore](turnspan/store.py) defines cursor behavior. [Store checks](turnspan/store_checks.py) exercise the app’s implementation. | [Store regressions](tests/test_store.py), especially `test_core_store_check_detects_repeated_visible_page` |
| A turn finishes with the wrong state or releases an event too early | [Turn execution](turnspan/_turn_execution.py) records the outcome. [Event delivery](turnspan/_turn_events.py) applies the persistence and visibility rules. | [Turn outcomes](tests/test_turns.py) and [reviewed delivery](tests/test_reviewed_delivery.py) |
| An approval fails after restoring its saved state | [Agents checkpoints](turnspan/_agent_checkpoints.py) encode and restore SDK state. | [Approval pause and resume](tests/test_agent_approvals.py) |

## License
This project is licensed under the [Apache License 2.0](LICENSE).
