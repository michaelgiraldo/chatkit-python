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

Check the published ChatKit JS types alongside the Python SDK. For Turnspan 16
the references are [ChatKit JS 1.9.0](https://github.com/openai/chatkit-js/releases/tag/%40openai%2Fchatkit%401.9.0)
and [the React wrapper 1.6.1](https://github.com/openai/chatkit-js/releases/tag/%40openai%2Fchatkit-react%401.6.1).
The demo loads the web component from OpenAI's CDN. Run the installed-wheel
browser checks using `make browser-install` and `make browser-check` to
verify the runtime users receive. When updating the Agents SDK, test
[approval recovery](../guides/tool-approvals.md#recover-after-a-restart)
and repeat the [SDK-specific checks](../migrations/14-to-15.md#check-tools-that-pause-for-approval)
before changing the guidance for affected versions.

## SDK checks for Turnspan 17

Turnspan 16 tests OpenAI Python `3.68.0` and Agents SDK `0.27.0`. On
December 13, 2026, [OpenAI Python 3.69.0](https://github.com/openai/openai-python/pull/4405)
and [Agents SDK 0.28.0](https://github.com/openai/openai-agents-python/pull/6642)
were release candidates. Recheck the published packages before raising
either minimum or changing the Agents SDK upper bound.

### What the previews showed

Local wheels built from [OpenAI Python `5d1ec2d`](https://github.com/openai/openai-python/commit/5d1ec2d1d893af05b06352d2871dba59eb4a0328)
and [Agents SDK `53c5256`](https://github.com/openai/openai-agents-python/commit/53c5256b37d485e7d45465da967488dfdbe6bf4c)
passed all 670 Turnspan tests on Python 3.14 and 3.15, both independently
and together. The other dependencies stayed locked. Both previews together
also resumed waiting and accepted approvals saved by the Turnspan 16 SDK
pair, in streaming and reviewed-text delivery.

The [nested approval regression](https://github.com/openai/openai-agents-python/pull/6657)
showed a difference the Turnspan suite did not cover. After restoring JSON,
the output extractor received `agent_tool_invocation=None` on 0.27.0.
The preview preserved the tool name, call ID and arguments on approval and
rejection, with both streamed and non-streamed resume. Keep the
[0.27.0 warning](../migrations/14-to-15.md#check-tools-that-pause-for-approval)
for apps running that version.

### Before adopting the published SDKs

1. **Approvals and guardrails.** Run the installed approval and restart
   tests. Check that the nested extractor receives its invocation and an
   [unfinished input guardrail](https://github.com/openai/openai-agents-python/pull/6662)
   cannot lead to a review. Recheck SDK serialization of guardrail names,
   handoffs and nested runs. Agents 0.27 exposes child policy and wrapped
   handoff targets through private attributes used in `_approval_inputs.py`.
   Verify these against the published SDK. Repeat with waiting and accepted
   checkpoints written by Turnspan 16.
2. **Tool retries.** Exercise [local MCP approvals](https://github.com/openai/openai-agents-python/pull/6660)
   with prefetched tools and [hosted MCP replay rules](https://github.com/openai/openai-agents-python/pull/6663)
   after a lost response. Check that a repeated approval or transport retry
   cannot repeat a completed side effect.
3. **Diagnostics.** Evaluate [retry and call observers](https://github.com/openai/openai-python/pull/4404)
   for counts and wait times. A provider call can finish when the SDK
   hands back the stream. Keep Turnspan's delivery outcome separate. A plain
   timeout still needs [reliable attribution](https://github.com/openai/openai-agents-python/issues/6708)
   before labeling it a model, tool or guardrail failure.
4. **Cancellation.** Test a second cancellation during [SDK cleanup](https://github.com/openai/openai-agents-python/pull/6644).
   Check for one request outcome, released resources and a usable next turn.

Repeat the comparison with the published versions on both Python series.
For example, if the versions above ship unchanged, run these commands from
the development checkout before updating its dependency declarations.

```sh
for py in 3.14 3.15; do
  make sdk-check FULL=1 TURNSPAN_PYTHON="$py" OPENAI_VERSION=3.69.0 || exit 1
  make sdk-check FULL=1 TURNSPAN_PYTHON="$py" AGENTS_VERSION=0.28.0 || exit 1
  make sdk-check FULL=1 TURNSPAN_PYTHON="$py" OPENAI_VERSION=3.69.0 AGENTS_VERSION=0.28.0 || exit 1
done
```

After updating the dependency ranges and lockfile, repeat the
[installed-wheel and migration checks](releasing.md#prepare-the-candidate-locally).

## Questions to revisit

| Upstream topic | When to revisit |
| --- | --- |
| [Filtered handoffs](https://github.com/openai/openai-agents-python/issues/6408#issuecomment-7639318101) | The SDK intentionally rejects a checkpoint with a missing completed tool result. If retention is permitted, keep the call and result together in saved history and filter each model request with `call_model_input_filter`. Test the resumed run and the next turn. |
| [Duplicated streamed assistant text](https://github.com/openai/chatkit-python/pull/141) | When upstream changes accumulation, test a retained content part through delivery, disconnect, and reload. Compare the result with Turnspan's stream lifecycle regression before removing its fix. |
| [Inline PDF and provider storage](https://github.com/openai/chatkit-python/issues/109) | A mocked transport shows what leaves the server. To establish what the provider retains, use provider-side evidence and a synthetic document. |
| [Source typing with mypy](https://github.com/openai/chatkit-python/pull/7) | Turnspan checks the source and installed wheel with Pyright. Revisit if a consuming app identifies a concrete problem with the published types. |

[Upstream releases](https://github.com/openai/chatkit-python/releases) ·
[Open issues](https://github.com/openai/chatkit-python/issues) ·
[Open pull requests](https://github.com/openai/chatkit-python/pulls)
