# Contribute to Turnspan

Bug reports, documentation fixes, examples and code changes are welcome.

- **Report a bug or suggest a feature.** Search [Turnspan issues](https://github.com/michaelgiraldo/chatkit-python/issues)
  first. Add new evidence to an existing report or open a new issue.
- **Report a security issue.** Follow the [private reporting instructions](SECURITY.md).
  Keep details out of public issues and pull requests.
- **Contribute to OpenAI’s ChatKit SDK.** Follow the [upstream workflow](docs/maintainers/upstream.md)
  for changes intended for `openai/chatkit-python`.

## Send a Turnspan pull request

1. Fork [Turnspan](https://github.com/michaelgiraldo/chatkit-python) and
   create a branch from its latest `main`. Maintainers working directly in
   this repository use a `codex/` branch from `origin/main`.
2. Keep the change focused. For a bug fix, add a regression test that fails
   before the fix and passes afterward. For a documentation change, follow
   the [manual checks](#update-the-manual).
3. [Run the relevant checks](#run-the-checks). Review each commit and the
   combined diff before pushing. Use synthetic examples and test data.
   Keep credentials, private logs and real conversations out of the branch.
4. Open a pull request targeting **`michaelgiraldo/chatkit-python:main`**.
   Check the destination before submitting. Explain the change and include
   your test results.

Use the code, tests and [manual](docs/index.md) in the same checkout. The
[public manual](https://michaelgiraldo.github.io/chatkit-python/) follows
[the stable release record](stable-release.toml) and can lag behind `main`.

## Find the code and a regression test

Start at the row that matches the symptom. Trace an incoming message from
[request parsing](turnspan/protocol.py) through [dispatch](turnspan/server.py)
to [turn execution](turnspan/_turn_execution.py) and [event delivery](turnspan/_turn_events.py).

| Symptom | Start here | Reproduce with |
| --- | --- | --- |
| HTTP status, stream error or request ID is wrong | [FastAPI](turnspan/fastapi.py), [request scope](turnspan/_request.py) | [Errors](tests/test_error_contract.py), [request isolation](tests/test_request_context.py) |
| A reference or completion is missing | [Lifecycle](turnspan/_lifecycle.py), [diagnostics](turnspan/diagnostics.py) | [Diagnostic contract](tests/test_diagnostic_contract.py), [admission](tests/test_admission_diagnostics.py), [logging and tracing](tests/test_observability.py) |
| A failure report masks the original outcome | [Reporting](turnspan/logger.py), [recovery](turnspan/_recovery.py) | [Reporting isolation](tests/test_reporting_isolation.py), [recovery policy](tests/test_recovery_policy.py) |
| Stop or disconnect loses part of a reply | [Partial items](turnspan/_pending_items.py), [stream tasks](turnspan/_turn_stream.py) | [Lifecycle](tests/test_stream_lifecycle.py), [Uvicorn disconnect](tests/test_http_disconnect.py) |
| An event arrives before its write finishes | [Turn execution](turnspan/_turn_execution.py), [event delivery](turnspan/_turn_events.py) | [Final reply](tests/test_native_completion.py), [reviewed delivery](tests/test_reviewed_delivery.py) |
| Reopening a thread exposes private items or skips a page | [Browser output](turnspan/_browser_output.py), [server](turnspan/server.py) | [Visibility](tests/test_visible_history.py), [paging](tests/test_server_history.py) |
| A follow-up forgets a tool result | [Agent runtime](turnspan/_agent_runtime.py), [model history](turnspan/memory.py) | [Native history](tests/test_native_history.py), [handoffs](tests/test_model_handoffs.py) |
| A retry selects the wrong message or loses later replies | [Store contract](turnspan/store.py), [SQLite](turnspan/sqlite.py) | [Retry admission](tests/test_retry_admission.py), [ordering](tests/test_turn_order.py) |
| A custom store fails a contract check | [Store checks](turnspan/store_checks.py), [implementation guide](docs/guides/custom-store.md) | [Store regressions](tests/test_store.py) |
| An approval fails after a restart | [Checkpoints](turnspan/_agent_checkpoints.py) | [Pause and resume](tests/test_agent_approvals.py), [store](tests/test_approval_store.py) |
| A file cannot be attached or deleted | [Attachment services](turnspan/attachments.py), [server](turnspan/server.py) | [Capabilities](tests/test_attachment_capabilities.py), [media](tests/test_server_media.py) |
| A widget edit or browser callback repeats | [Actions](turnspan/actions.py), [browser tools](turnspan/_client_tools.py) | [Revisions](tests/test_widget_revisions.py), [actions](tests/test_server_actions.py) |
| A citation, image preview or reply ID is wrong | [Agent output](turnspan/_agent_output.py) | [Conversion](tests/test_agent_output.py), [SDK streaming](tests/test_openai_sdk_stream.py) |

Use the [local candidate guide](docs/guides/pin-the-fork.md#try-a-local-turnspan-candidate)
to reproduce an app issue against an unpublished checkout.

For a live failure, start with the [request ID and saved outcome](docs/guides/troubleshoot.md).
For a stalled process, use [asyncio introspection](https://docs.python.org/3.14/library/asyncio-tools.html)
with `python -m asyncio ps PID` or `python -m asyncio pstree PID`. Look for
`chatkit-http-send` and `chatkit-http-disconnect` at the HTTP boundary,
`turnspan-turn` and `turnspan-turn-owner` during execution, and
`chatkit-agent-event` and `chatkit-context-event` while reading agent events.

## Run the checks

Install `uv` and `make`. Run `make sync` from the repository root, reproduce
the failure with a focused test, then run `make check`. It checks formatting,
lint, types, tests, the strict manual build and local links.

| What to verify | Command |
| --- | --- |
| One regression | `make test TESTS='tests/test_fastapi.py -k missing_thread'` |
| Full suite on Python 3.15 | `make test TURNSPAN_PYTHON=3.15` |
| Direct minimums against `uv.lock`, available updates and known vulnerabilities | `make dependency-check` |
| Check direct minimums and run the full suite with all runtime extras | `make sdk-min-check` |
| A specific SDK pair | `make sdk-check OPENAI_VERSION=3.68.0 AGENTS_VERSION=0.27.0` |
| Imports, types and extras in a working-tree wheel | `make wheel-check` |
| Wheel checks, installed app and [Turnspan 15 database upgrade](tests/migrate_sqlite.py) on Python 3.14 and 3.15 | `make candidate-check` |
| Installed app plus Chromium against the working tree | `make browser-install` once, then `make browser-check` |
| Wheel built from committed `HEAD`, including Chromium | `make browser-install` once, then `make release-check` |
| Published manual and install link | `make stable-docs` |

For `sdk-check`, omit one SDK to use its locked version. Add `FULL=1` to
run the full suite for that pair. To test CPython 3.14t and 3.15t, select
`run_canary` in the
[free-threaded workflow](.github/workflows/free-threaded.yml).

## Update the manual

Use **Turnspan** in prose and `turnspan` for Python imports. See
[Turnspan name and artwork](docs/maintainers/brand.md) for the editable
assets and guidance on the shared README introduction.

Run `make serve-docs` to preview the branch. Use `make demo` to exercise the
[scripted example](docs/quickstart.md). When changing a public API, update
the relevant guide, [module page](docs/api/turnspan/) and Python docstrings.
Zensical generates the signatures from source. Link to Markdown headings
that also exist on GitHub.

Add new pages to [zensical.toml](zensical.toml) and stage them before
`make docs-check`. The [link checker](scripts/check-docs-links.py) uses the
Git index to detect links to files missing from a commit. For breaking
changes, update the [migration guide](docs/migrations/15-to-16.md) and
[changelog](docs/release.md). Follow the [release guide](docs/maintainers/releasing.md)
to verify the exact commit and advance the published manual.
