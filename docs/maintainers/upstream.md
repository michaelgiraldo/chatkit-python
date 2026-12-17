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
| Providers | Agents SDK execution, normalized native exchanges, provider response IDs, and stored SDK checkpoints. | Exercise replay, retry, and restored approvals against the SDK. Check the supported SDK ranges and the behavior of saved runs. |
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

Check the published ChatKit JS types alongside the Python SDK. For Turnspan 17
the references are [ChatKit JS 1.9.0](https://github.com/openai/chatkit-js/releases/tag/%40openai%2Fchatkit%401.9.0)
and [the React wrapper 1.6.1](https://github.com/openai/chatkit-js/releases/tag/%40openai%2Fchatkit-react%401.6.1).
The demo loads the web component from OpenAI's CDN. Run the installed-wheel
browser checks using `make browser-install` and `make browser-check` to
verify the runtime users receive. When updating the Agents SDK, test
[approval recovery](../guides/tool-approvals.md#recover-after-a-restart)
and repeat the [SDK-specific checks](../migrations/14-to-15.md#check-tools-that-pause-for-approval)
before changing the guidance for affected versions.

## SDK checks for Turnspan 17

Turnspan 17 pairs [OpenAI Python 3.72.0](https://github.com/openai/openai-python/releases/tag/v3.72.0)
with [Agents SDK commit `459fa52`](https://github.com/openai/openai-agents-python/commit/459fa525129d34dbfebe025669888b609bea59de)
from upstream `main`. The snapshot and the [published 0.27.0 package](https://github.com/openai/openai-agents-python/releases/tag/v0.27.0)
report the same version. Keep the full Git revision in `pyproject.toml`,
`uv.lock` and the wheel requirement. Check the installed SDK's
[`direct_url.json`](../guides/pin-the-fork.md#verify-the-turnspan-17-sdk)
after a clean install and an upgrade from Turnspan 16.

The client's agent session outcomes describe the hosted Sessions API.
For a Turnspan request, check the [provider's HTTP attempts](../guides/troubleshoot.md#decide-whether-to-repeat-an-action),
Turnspan's delivery outcome and the saved turn separately.

### Check the next Agents release

**Target Turnspan 18 for the published Agents SDK 0.28 upgrade.**
Start with a Turnspan 17 worker on the pinned revision. Save a pending
review, an accepted decision and a waiting browser callback. Reopen each
with the candidate SDK and verify that only one successor runs. Keep
the Turnspan 16 migration fixtures on their original dependencies.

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
  with both fresh runs and waiting or accepted Turnspan 16 checkpoints.
  Older runs can lack evidence of a cancelled check. Keep Turnspan's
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

For Turnspan 18, test [Agents 0.28.0](https://github.com/openai/openai-agents-python/pull/6642)
from PyPI with the locked client once available. Use the actual published
version if the release number changes.

```sh
for py in 3.14 3.15; do
  make sdk-check FULL=1 TURNSPAN_PYTHON="$py" AGENTS_VERSION=0.28.0 || exit 1
done
```

After verifying the published SDK, replace the direct Git requirement
with the tested version range, regenerate `uv.lock` and repeat the
[installed-wheel and migration checks](releasing.md#prepare-the-candidate-locally).
Update the Turnspan 18 migration guide, install commands and changelog.
Keep the Turnspan 17 instructions tied to its original Git dependency.

## Questions to revisit

| Upstream topic | When to revisit |
| --- | --- |
| [Filtered handoffs](https://github.com/openai/openai-agents-python/issues/6408#issuecomment-7639318101) | The SDK intentionally rejects a checkpoint with a missing completed tool result. If retention is permitted, keep the call and result together in saved history and filter each model request with `call_model_input_filter`. Test the resumed run and the next turn. |
| [Duplicated streamed assistant text](https://github.com/openai/chatkit-python/pull/141) | When upstream changes accumulation, test a retained content part through delivery, disconnect, and reload. Compare the result with Turnspan's stream lifecycle regression before removing its fix. |
| [Browser tool call IDs](https://github.com/openai/chatkit-python/pull/145) | Compare the client and server tool IDs through callback and reload in `test_openai_sdk_stream.py` before adapting an upstream patch. |
| [Mention labels](https://github.com/openai/chatkit-python/pull/144) | Check that mentions sharing a display label resolve by their distinct IDs in `test_agent_input.py`. |
| [Inline PDF and provider storage](https://github.com/openai/chatkit-python/issues/109) | A mocked transport shows what leaves the server. To establish what the provider retains, use provider-side evidence and a synthetic document. |
| [Source typing with mypy](https://github.com/openai/chatkit-python/pull/7) | Turnspan checks the source and installed wheel with Pyright. Revisit if a consuming app identifies a concrete problem with the published types. |

[Upstream releases](https://github.com/openai/chatkit-python/releases) ·
[Open issues](https://github.com/openai/chatkit-python/issues) ·
[Open pull requests](https://github.com/openai/chatkit-python/pulls)
