# Contribute to Turnspan

Bug reports, documentation fixes, examples and code changes are welcome.

- **Report a bug or suggest a feature.** Search [Turnspan issues](https://github.com/michaelgiraldo/chatkit-python/issues)
  first. Add new evidence to an existing report or open a new issue.
- **Report a security issue.** Follow the [private reporting instructions](SECURITY.md).
  Keep details out of public issues and pull requests.
- **Contribute to OpenAI’s ChatKit SDK.** Follow the [upstream workflow](docs/maintainers/upstream.md)
  for changes intended for `openai/chatkit-python`.

## Send a Turnspan pull request

1. Fork [Turnspan](https://github.com/michaelgiraldo/chatkit-python), clone
   your fork and branch from the latest `main`. Maintainers working directly
   in this repository use a `codex/` branch from `origin/main`.
2. Install Git, `uv` and `make`, then run `make sync` from the repository root.
3. Keep the change focused. For a bug, [find the relevant code and tests](#find-the-code-and-a-regression-test)
   and add a test that fails before the fix and passes afterward. For a
   documentation change, follow the [manual checks](#update-the-manual).
4. Run `make check` and any [additional checks](#run-the-checks) for your
   change. Review each commit and the combined diff before pushing. Use
   synthetic examples and test data. Keep credentials, private logs and
   real conversations out of the branch.
5. Open a pull request targeting **`michaelgiraldo/chatkit-python:main`**.
   Check the destination before submitting. Explain the change and include
   your test results.

Use the code, tests and [manual](docs/index.md) in the same checkout. The
[public manual](https://michaelgiraldo.github.io/chatkit-python/) follows
[the latest verified release](https://github.com/michaelgiraldo/chatkit-python/releases/latest) and can lag behind `main`.

## Run the checks

`make check` covers formatting, lint, types, tests, the strict manual build
and local links. Choose additional checks based on what changed.

### Tests and Python versions

- Run one regression with `make test TESTS='tests/test_fastapi.py -k missing_thread'`.
- Run the full suite on Python 3.15 with `make test TURNSPAN_PYTHON=3.15`.
- For CPython 3.14t and 3.15t, select `run_canary` in the
  [free-threaded workflow](.github/workflows/free-threaded.yml).

### Dependencies and SDKs

- `make dependency-check` compares direct minimums with `uv.lock` and
  checks for updates and known vulnerabilities.
- `make sdk-min-check` checks direct minimums and runs the full suite with
  all runtime extras.
- Run `make sdk-check OPENAI_VERSION=3.77.0` to test the OpenAI client
  with the locked Agents SDK Git revision. Leave `AGENTS_VERSION` and
  `AGENTS_REVISION` unset to keep that revision. Add `FULL=1` for the full suite. See the
  [SDK checks](docs/maintainers/upstream.md#sdk-checks).

### Wheels and browser tests

- `make wheel-check` checks imports, types and extras in a wheel built
  from the working tree.
- `make candidate-check` verifies the installed app and all wheel extras.
  It opens [databases written by the previous release](tests/migrate_sqlite.py),
  checks which [approvals can resume](tests/migrate_approvals.py) and completes
  [browser callbacks](tests/migrate_callbacks.py) on Python 3.14 and 3.15.
- Run `make browser-install` once to install Chromium. Use `make browser-check`
  to test the installed app from the working tree or `make release-check`
  to verify the wheel built from committed `HEAD` in Chromium.

## Update the manual

Use **Turnspan** in prose and `turnspan` for Python imports. See
[Turnspan name and artwork](docs/maintainers/brand.md) for the editable
assets and guidance on the shared README introduction.

Run `make serve-docs` to preview the branch. Use `make demo` to exercise the
[scripted example](docs/quickstart.md). When changing a public API, update
the relevant guide, [module page](docs/api/turnspan/) and Python docstrings.
Zensical generates the signatures from source. Run `make api-check` to compare
public declarations with the previous release wheel. Link to Markdown headings
that also exist on GitHub.

Add new pages to [zensical.toml](zensical.toml) and stage them before
`make docs-check`. The [link checker](scripts/check-docs-links.py) uses the
Git index to detect links to files missing from a commit. For breaking
changes, update the [migration guide](docs/migrations/23-to-24.md) and
[changelog](docs/release.md). Follow the [release guide](docs/maintainers/releasing.md)
to verify the exact commit and advance the published manual. Use
`make stable-docs` to check the published manual and install link.

## Find the code and a regression test

Trace an incoming message from [request parsing](turnspan/protocol.py)
through [dispatch](turnspan/server.py), [admission](turnspan/_admission.py),
[turn execution](turnspan/_turn_execution.py) and [event delivery](turnspan/_turn_events.py).

### Requests and diagnostics

- **Wrong HTTP status, stream error or request ID.**
  Check [FastAPI](turnspan/fastapi.py) and [request scope](turnspan/_request.py).
  Test [errors](tests/test_error_contract.py) and [request isolation](tests/test_request_context.py).
- **Missing reference or completion.**
  Check [lifecycle](turnspan/_lifecycle.py) and [diagnostics](turnspan/diagnostics.py).
  Test the [diagnostic contract](tests/test_diagnostic_contract.py),
  [admission](tests/test_admission_diagnostics.py) and [logging and tracing](tests/test_observability.py).
- **A failure report masks the original outcome.**
  Check [reporting](turnspan/logger.py) and [recovery](turnspan/_recovery.py).
  Test [reporting isolation](tests/test_reporting_isolation.py) and [recovery policy](tests/test_recovery_policy.py).

### Execution and recovery

- **A correction misses a running agent.**
  Check [admission](turnspan/_steering.py) and [queue storage](turnspan/_sqlite_live_input.py).
  Test [live input](tests/test_live_input.py) and [SQLite isolation](tests/test_sqlite_live_input.py).
- **A repeated send starts another turn.**
  Check [operation keys](turnspan/_admission.py) and [SQLite receipts](turnspan/_sqlite_execution.py).
  Test [duplicate sends](tests/test_operation_keys.py).
- **A tool starts after another worker took over.**
  Check [run hooks](turnspan/_run_policy.py) and [execution status](turnspan/execution.py).
  Test [ownership](tests/test_execution_ownership.py) and [stale forms](tests/test_execution.py).
- **A worker stops during an external write.**
  Follow [the recovery guide](docs/guides/execution.md) and run the
  [process exit tests](tests/test_effect_recovery.py) with synthetic tools.

### Streaming and replies

- **Stop or disconnect loses part of a reply.**
  Check [partial items](turnspan/_pending_items.py) and [stream tasks](turnspan/_turn_stream.py).
  Test the [stream lifecycle](tests/test_stream_lifecycle.py) and [Uvicorn disconnect](tests/test_http_disconnect.py).
- **An event arrives before its write finishes.**
  Check [turn execution](turnspan/_turn_execution.py) and [event delivery](turnspan/_turn_events.py).
  Test [final replies](tests/test_native_completion.py) and [reviewed delivery](tests/test_reviewed_delivery.py).
- **Wrong citation, image preview or reply ID.**
  Check [agent output](turnspan/_agent_output.py).
  Test [conversion](tests/test_agent_output.py) and [SDK streaming](tests/test_openai_sdk_stream.py).

### History and retries

- **Reopening a thread exposes private items or skips a page.**
  Check [browser output](turnspan/_browser_output.py) and the [server](turnspan/server.py).
  Test [visibility](tests/test_visible_history.py) and [paging](tests/test_server_history.py).
- **A follow-up forgets a tool result.**
  Check the [agent runtime](turnspan/_agent_runtime.py) and [model history](turnspan/memory.py).
  Test [native history](tests/test_native_history.py),
  [browser callbacks](tests/test_callback_history.py) and [handoffs](tests/test_model_handoffs.py).
- **A provider drops or mixes up tool results.**
  [Check call IDs and stream indexes](docs/concepts/model-memory.md#keep-tool-results-distinct).
  The SDK and installed-wheel checks exercise [replay](tests/test_provider_replay.py),
  [parallel streams](tests/test_provider_streams.py) and [request counts](tests/test_replay_diagnostics.py)
  with synthetic inputs. Test your own adapter separately.
- **A retry selects the wrong message or loses later replies.**
  Check the [store contract](turnspan/store.py) and [SQLite retry transactions](turnspan/_sqlite_retry.py).
  Test [admission](tests/test_retry_admission.py), [publication](tests/test_retry_publication.py)
  and [ordering](tests/test_turn_order.py).

### Storage, approvals and actions

- **A custom store fails a contract check.**
  Compare the [store checks](turnspan/store_checks.py) with the [implementation guide](docs/guides/custom-store.md).
  Run the [store regressions](tests/test_store.py).
- **An approval fails after a restart.**
  Check [checkpoints](turnspan/_agent_checkpoints.py) and [tool resolution](turnspan/_approval_tools.py).
  Test [argument and owner verification](tests/test_approval_arguments.py),
  [pause and resume](tests/test_agent_approvals.py) and [approval storage](tests/test_approval_store.py).
- **A guardrail changes another check's input.**
  Check [structured input isolation](turnspan/agents.py) and the
  [nested tool regression](tests/test_input_isolation.py).
- **A file cannot be attached or deleted.**
  Check [attachment services](turnspan/attachments.py) and the [server](turnspan/server.py).
  Test [capabilities](tests/test_attachment_capabilities.py) and [media](tests/test_server_media.py).
- **A widget fails to start or resume an agent.**
  Check the [handler contract](docs/concepts/actions.md#hand-off-to-the-agent)
  and [handoff regressions](tests/test_action_handoffs.py).
- **A widget edit or browser callback repeats.**
  Check [actions](turnspan/actions.py) and [browser tools](turnspan/_client_tools.py).
  Test [widget revisions](tests/test_widget_revisions.py) and [actions](tests/test_server_actions.py).

### Troubleshoot a running app

Use the [local candidate guide](docs/guides/pin-the-fork.md#try-a-local-turnspan-candidate)
to reproduce an app issue against an unpublished checkout.

For a live failure, start with the [request ID and saved outcome](docs/guides/troubleshoot.md).
For a stalled process, use [asyncio introspection](https://docs.python.org/3.14/library/asyncio-tools.html)
with `python -m asyncio ps PID` or `python -m asyncio pstree PID`. Look for
`chatkit-http-send` and `chatkit-http-disconnect` at the HTTP boundary,
`turnspan-turn` and `turnspan-turn-owner` during execution, and
`chatkit-agent-event` and `chatkit-context-event` while reading agent events.
