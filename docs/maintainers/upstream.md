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

## Questions to revisit

| Upstream topic | When to revisit |
| --- | --- |
| [Nested agent approvals](https://github.com/openai/openai-agents-python/pull/6657) | Agents SDK 0.27.0 loses `agent_tool_invocation` when resuming a nested tool from JSON. When a release includes this fix, save and restore a real checkpoint and verify the tool name, call ID, and arguments in the output extractor. Keep the migration warning for affected versions. |
| [Filtered handoffs](https://github.com/openai/openai-agents-python/issues/6408#issuecomment-7639318101) | The SDK intentionally rejects a checkpoint with a missing completed tool result. If retention is permitted, keep the call and result together in saved history and filter each model request with `call_model_input_filter`. Test the resumed run and the next turn. |
| [Duplicated streamed assistant text](https://github.com/openai/chatkit-python/pull/141) | When upstream changes accumulation, test a retained content part through delivery, disconnect, and reload. Compare the result with Turnspan's stream lifecycle regression before removing its fix. |
| [Inline PDF and provider storage](https://github.com/openai/chatkit-python/issues/109) | A mocked transport shows what leaves the server. To establish what the provider retains, use provider-side evidence and a synthetic document. |
| [Source typing with mypy](https://github.com/openai/chatkit-python/pull/7) | Turnspan checks the source and installed wheel with Pyright. Revisit if a consuming app identifies a concrete problem with the published types. |

[Upstream releases](https://github.com/openai/chatkit-python/releases) ·
[Open issues](https://github.com/openai/chatkit-python/issues) ·
[Open pull requests](https://github.com/openai/chatkit-python/pulls)
