# Work on Turnspan

## Preview this checkout

From the root of the checkout, run `make serve-docs` and open the local URL
printed by Zensical. The guides, examples, and Python API reference belong to
the same source tree. Each checked-in API page introduces a module and
Zensical generates its signatures from Python during the build. Use this
preview when following a branch or pull request.

Run `make demo` with `uv` and `make` installed to try the checkout in the
official ChatKit browser. Open [the local demo](http://127.0.0.1:8000/) and
send `hello`. The demo uses a scripted model and needs no model API key.

## Run the checks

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
| The public release manual and its install link | `make stable-docs` (output in `build/stable-docs/`) |
| Documentation during editing | `make serve-docs` to preview, `make docs-check` to build |

For `sdk-check`, set `OPENAI_VERSION`, `AGENTS_VERSION`, or both. An omitted
SDK uses its locked version. Add `FULL=1` to run the full suite for that
pair. The [free-threaded Python workflow](.github/workflows/free-threaded.yml)
runs the suite on CPython 3.14t when you select `run_canary` and checks that
the GIL stays disabled.

The [local candidate guide](docs/guides/pin-the-fork.md) covers testing
your own app. Follow the [release process](docs/maintainers/releasing.md)
to publish a verified wheel and update the stable install command.
For changes from OpenAI, follow the [upstream review guide](docs/maintainers/upstream.md).
When adding a public module, add its Markdown page under the
[API reference](docs/api/turnspan/) and list it in [zensical.toml](zensical.toml).
Link from guides to headings written in Markdown so the same links work on
GitHub and in the rendered manual.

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
