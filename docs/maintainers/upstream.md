# Maintaining the ChatKit fork

Use this guide when reviewing upstream changes or deciding whether a fix
belongs in Turnspan, upstream ChatKit, or the Agents SDK.

## Integration boundaries

The last reviewed upstream commit is
[`abcac0a`](https://github.com/openai/chatkit-python/commit/abcac0a99aa22e936f24d14d80ddb630f2c1ee3e),
released as ChatKit 1.6.6. Review changes by the behavior they affect and
check whether Turnspan can use the patch directly.

| Area | Turnspan owns | How to review an upstream change |
| --- | --- | --- |
| Browser requests, events, widgets, and templates | Transport delivery, public event projection, and typed Python widget construction. | Compare the upstream browser contract first. Adapt the parser, encoder, or widget model where that contract changed. |
| Turns and storage | Turn ownership, durable interactions, attachment binding, and the packaged SQLite store. | Apply server changes at the affected transition. Exercise the SQLite transaction and installed consumer paths. |
| Providers | Agents SDK execution, normalized native exchanges, provider response IDs, and stored SDK checkpoints. | Exercise replay, retry, and restored approvals against the SDK. Check the installed SDK source and the behavior of saved runs. |
| Packaging and releases | Python 3.14 minimum, wheel verification on 3.14 and 3.15, optional extras, and GitHub releases. | Review relevant dependency and build changes against Turnspan's install paths. |

## Prepare an upstream contribution

1. Check the [issues](https://github.com/openai/chatkit-python/issues) and
   [pull requests](https://github.com/openai/chatkit-python/pulls) for the
   same behavior. Reproduce it on `upstream/main` with synthetic input.
2. Start a separate branch from the fetched `upstream/main`. Keep the patch
   to one fix and its regression. Run the focused test, then `make test`,
   `make lint` and `make pyright` in that checkout.
3. Inspect `git log -p upstream/main..HEAD` and `git diff upstream/main...HEAD`
   before publishing. Check the PR text and attachments for private data.
   Push only the named branch to the fork and target `openai/chatkit-python:main`.

When upstream ships a fix, compare it with Turnspan's regression case before
retiring duplicated code. Record the behavior and tests in the integration PR.

## Review new upstream changes

Before preparing a release, fetch upstream `main` and tags. Compare
`upstream/main` with the last reviewed upstream commit. Check upstream releases
and merged pull requests alongside open issues and pull requests. Update the
reviewed commit above after checking the range. Record each behavior change
and its regression in the corresponding commit or PR.

Check the published ChatKit JS types alongside the Python SDK.
The current references are [ChatKit JS 1.9.0](https://github.com/openai/chatkit-js/releases/tag/%40openai%2Fchatkit%401.9.0)
and [the React wrapper 1.6.1](https://github.com/openai/chatkit-js/releases/tag/%40openai%2Fchatkit-react%401.6.1).
The demo loads the web component from OpenAI's CDN. Run the installed-wheel
browser checks using `make browser-install` and `make browser-check` to
verify the runtime users receive. When updating the Agents SDK, test
[approval recovery](../guides/tool-approvals.md#recover-after-a-restart)
and repeat the [SDK-specific checks](../migrations/14-to-15.md#check-tools-that-pause-for-approval)
before changing the guidance for affected versions.

## SDK checks

This checkout pins [Agents SDK commit `2f528e5`](https://github.com/openai/openai-agents-python/commit/2f528e51155b440faded31ef9b6739e13d2396cc)
and locks [OpenAI Python 3.77.0](https://github.com/openai/openai-python/releases/tag/v3.77.0).
The pinned source, the Turnspan 23 pin and the index release all report
`0.30.0`. Check the installed Git revision in the `sdk-check` output before
comparing results. Use the installation check for the corresponding
wheel, [Turnspan 24](../migrations/23-to-24.md#verify-the-sdk-source) or
[Turnspan 23](../migrations/22-to-23.md#verify-the-sdk-source).

- A [resumed handoff](https://github.com/openai/openai-agents-python/pull/6883)
  must filter earlier results from the interrupted turn. The 0.28 and 0.29
  releases exposed a filtered result in the next model request. Exercise
  approval and rejection in `tests/test_approval_handoffs.py`.
- A per-request filter can shorten [structured tool outputs](https://github.com/openai/openai-agents-python/pull/6806)
  while retaining originals in local history. Exercise streaming and
  reviewed text in `tests/test_native_history.py`.
- Check that SDK input queues cannot bypass Turnspan admission. Exercise
  provider pauses, 429 budgets and usage accounting in
  `tests/test_agent_run_policy.py`. Check that resumed runs count only
  model responses observed during the new request.

The client's agent session outcomes describe the hosted Sessions API.
For a Turnspan request, check the [provider's HTTP attempts](../guides/troubleshoot.md#decide-whether-to-repeat-an-action),
Turnspan's delivery outcome and the saved turn separately.

### Replace the Agents SDK Git pin

Compare the candidate with the
[changes since 0.30.0](https://github.com/openai/openai-agents-python/compare/v0.30.0...2f528e51155b440faded31ef9b6739e13d2396cc).
Before restoring an index requirement, confirm the release includes
the behavior Turnspan uses. Rehearse the upgrade with the published
Turnspan 23 wheel as the writer.

- [Remote queues](https://github.com/openai/openai-agents-python/pull/7024)
  carry [corrections for a running agent](../guides/respond-to-user-message.md#correct-a-running-agent).
  Keep the queue scoped to a single user, thread and turn. Test duplicate
  IDs, stale producers and concurrent writes in `tests/test_live_input.py`
  and `tests/test_sqlite_live_input.py`. A queued message may remain unread.
- [Approval previews](https://github.com/openai/openai-agents-python/pull/7133)
  include defaults and converted values when available. Change a default
  after saving a review and confirm verification fails before execution.
  Treat an unavailable preview separately from an empty argument dictionary.
  Test both in `tests/test_approval_arguments.py`.
- [Declared handoffs](https://github.com/openai/openai-agents-python/pull/7154)
  and [changes to the default model](https://github.com/openai/openai-agents-python/pull/7183)
  affect the owner of a restored approval. Test reordered agent tools with
  dictionary settings across a change to `OPENAI_DEFAULT_MODEL`. Confirm
  only the selected tool runs. Ambiguous handoff destinations must fail
  before a review becomes visible.
- [Missing hosted MCP servers](https://github.com/openai/openai-agents-python/pull/7120)
  can stop SDK restoration. Keep Turnspan's earlier destination check before
  claiming a decision. Exercise moved and duplicate destinations in
  `tests/test_hosted_mcp_approvals.py`.
- [SDK guardrail isolation](https://github.com/openai/openai-agents-python/pull/7155)
  covers converted messages. Turnspan separately isolates structured lists
  at the start of a run. Have one check edit a nested field and verify the
  next check sees the original in `tests/test_input_isolation.py`.

### Check a candidate SDK

Add SDK integration tests to `SDK_TESTS` in `scripts/check_suites.py`.
The installed-wheel checks include that suite automatically. Keep the
tests runnable with the wheel, its extras and the copied examples.

Run the full suite on both Python versions. Use `AGENTS_VERSION` to select
an index release or `AGENTS_REVISION` to test a reviewed commit from the
official Agents SDK repository. Supply a full lowercase commit SHA. The
check verifies the installed source and leaves `uv.lock` unchanged. Omit
both options to reuse the locked source while checking an OpenAI Python
candidate. Change one SDK at a time, then test the pair together.

```sh
for py in 3.14 3.15; do
  make sdk-check FULL=1 TURNSPAN_PYTHON="$py" \
    AGENTS_REVISION=2f528e51155b440faded31ef9b6739e13d2396cc || exit 1
done
```

After updating the requirements and lockfile, run the
[installed-wheel and migration checks](releasing.md#verify-sqlite-upgrades)
using the previous release wheel and the SDK versions recorded for each
Python interpreter in `release/previous.json`.

- **Tool history.** Verify [independent calls and corrections](../concepts/model-memory.md#keep-tool-results-distinct)
  through both Responses and Chat Completions. If results disappear,
  check where the IDs first coincide. Before revisiting
  [Agents SDK #6444](https://github.com/openai/openai-agents-python/issues/6444#issuecomment-7461898605),
  establish how the provider distinguishes a new call from a replay.
- **Saved approvals.** Check [nested invocation metadata](https://github.com/openai/openai-agents-python/pull/6657)
  after approval and rejection. Verify the outer tool name, call ID and
  arguments survive a restart. Keep the
  [0.27.0 warning](../migrations/14-to-15.md#check-tools-that-pause-for-approval)
  for apps still on that version.
- **Input checks.** Recheck [unfinished guardrails](https://github.com/openai/openai-agents-python/pull/6662)
  with fresh runs and waiting or accepted checkpoints. Reject records
  without an input policy binding. Keep Turnspan's
  verification and test the SDK attributes used by `_approval_inputs.py`
  for delegated tools and wrapped handoffs.
- **Hosted tools.** After a timeout or HTTP 503, count sends on both
  initial requests and resumed approvals. Even with one HTTP retry allowed,
  expect [one send for hosted MCP](https://github.com/openai/openai-agents-python/pull/6663).
  Check external receipts separately.
- **Local tools.** Exercise [local MCP approvals](https://github.com/openai/openai-agents-python/pull/6660)
  with and without prefetched tools. A per-agent policy can write SDK
  state schema 1.27, which the published 0.27.0 build cannot read. Upgrade all
  workers before enabling it. Turnspan's SQLite schema is independent.
- **Failure attribution.** The [streaming diagnostic change](https://github.com/openai/openai-agents-python/pull/6727)
  adds `RunResultStreaming.failure_stage`. Read it only when
  `stream_events()` raises. Verify model, input and output guardrail
  timeouts. Keep ambiguous failures unclassified and test a second
  cancellation during [cleanup](https://github.com/openai/openai-agents-python/pull/6644).

## Questions to revisit

| Upstream topic | When to revisit |
| --- | --- |
| [Cancelled server-managed calls](https://github.com/openai/openai-agents-python/pull/7020) | Cancel between a function call and its result. Verify that recovery cannot rerun an effect with uncertain delivery. |
| [Responses token totals](https://github.com/openai/openai-agents-python/pull/7021) | Compare missing and explicit totals. Keep request counters independent of restored SDK totals. |
| [Thread status](https://github.com/openai/chatkit-python/pull/157), [request bounds](https://github.com/openai/chatkit-python/pull/156) and [templates](https://github.com/openai/chatkit-python/pull/155) | Compare upstream decisions against Turnspan's transaction checks, cursor pagination and trusted widget exports. Repeat browser tests before changing the limits. |
| [Filtered handoffs](https://github.com/openai/openai-agents-python/issues/6408#issuecomment-7639318101) | The SDK intentionally rejects a checkpoint with a missing completed tool result. If retention is permitted, keep the call and result together in saved history and filter each model request with `call_model_input_filter`. Test the resumed run and the next turn. |
| [Queued workflow events](https://github.com/openai/chatkit-python/pull/158) | Turnspan already tests that each published workflow keeps its task state. Recheck queued additions, updates and completion in `test_agents.py` before adapting an upstream change. |
| [Duplicated streamed assistant text](https://github.com/openai/chatkit-python/pull/141) | When upstream changes accumulation, test a retained content part through delivery, disconnect, and reload. Compare the result with Turnspan's stream lifecycle regression before removing its fix. |
| [Browser tool call IDs](https://github.com/openai/chatkit-python/pull/145) | Compare the client and server tool IDs through callback and reload in `test_openai_sdk_stream.py` before adapting an upstream patch. |
| [Mention labels](https://github.com/openai/chatkit-python/pull/144) | Check that mentions sharing a display label resolve by their distinct IDs in `test_agent_input.py`. |
| [Inline PDF and provider storage](https://github.com/openai/chatkit-python/issues/109) | A mocked transport shows what leaves the server. To establish what the provider retains, use provider-side evidence and a synthetic document. |
| [Source typing with mypy](https://github.com/openai/chatkit-python/pull/7) | Turnspan checks the source and installed wheel with Pyright. Revisit if a consuming app identifies a concrete problem with the published types. |

[Upstream releases](https://github.com/openai/chatkit-python/releases) ·
[Open issues](https://github.com/openai/chatkit-python/issues) ·
[Open pull requests](https://github.com/openai/chatkit-python/pulls)
