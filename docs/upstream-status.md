# Turnspan upstream status

## Integration boundaries

The last reviewed upstream commit is
[`abcac0a`](https://github.com/openai/chatkit-python/commit/abcac0a99aa22e936f24d14d80ddb630f2c1ee3e),
released as ChatKit 1.6.6. Review changes by the behavior they affect and
record whether Turnspan can take the upstream patch directly.

| Area | Turnspan owns | How to review an upstream change |
| --- | --- | --- |
| Browser requests, events, widgets, and templates | Transport delivery, public event projection, and typed Python widget construction. | Compare the upstream browser contract first. Adapt the parser, encoder, or widget model where that contract changed. |
| Turns and storage | Turn ownership, durable interactions, attachment binding, and the packaged SQLite store. | Apply server changes at the affected transition. Exercise the SQLite transaction and installed consumer paths. |
| Providers | Agents SDK execution, normalized native exchanges, provider response IDs, and stored SDK checkpoints. | Exercise replay, retry, and restored approvals against the SDK. Check the supported SDK ranges and the behavior of saved runs. |
| Packaging and releases | Python 3.14 minimum, wheel verification on 3.14 and 3.15, optional extras, and GitHub releases. | Review relevant dependency and build changes against Turnspan's install paths. |

Start a general upstream contribution from `upstream/main` and keep it to
the fix and a synthetic regression. When upstream ships an equivalent fix,
compare it with Turnspan's regression case and retire the duplicated fork
code when both paths meet the same expectation.

## Review new upstream changes

Before preparing a release, fetch upstream `main` and tags. Compare
`upstream/main` with the last reviewed upstream commit. Check upstream releases
and merged pull requests alongside open issues and pull requests. Record the
reviewed commit range and how Turnspan handled changes that affect the fork.

## December 9, 2026 follow-up

At this review, ChatKit Python `v1.6.6` at `abcac0a` was both the latest
upstream release and the tip of `main`. The browser type definitions were
ChatKit 1.9.0, and the React bindings were 1.6.1. The browser demo loads the
official ChatKit script and runs against the installed Python wheel.
[ChatKit Python 1.6.6](https://github.com/openai/chatkit-python/releases/tag/v1.6.6) ·
[ChatKit JS releases](https://github.com/openai/chatkit-js/releases)

Turnspan 14 adopted Agents SDK 0.27.0 for its fix to nested approvals and
changes to guardrail timing. The SDK restores its own run state. Turnspan
provides app-side message preparation before persistence and review IDs
that distinguish approvals even when provider call IDs repeat.
[Agents SDK 0.27.0](https://github.com/openai/openai-agents-python/releases/tag/v0.27.0) ·
[Turnspan 14 input and approval guide](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/guides/respond-to-user-message.md)

## December 7, 2026 follow-up

Turnspan 12 uses ChatKit `v1.6.6`, the `abcac0a` commit included in
Turnspan 11. This was the tip of upstream `main` at this review. We adapted the
upstream model example to use GPT-6.2 Sol in the quickstart and the model
picker. The picker example configures GPT-6 Luna as the app's default.
[ChatKit 1.6.6](https://github.com/openai/chatkit-python/releases/tag/v1.6.6) ·
[Upstream PR #142](https://github.com/openai/chatkit-python/pull/142)

The upstream streamed-content PR was open at this review. Turnspan carries its
own fix and regression coverage for doubled assistant text.
[Upstream PR #141](https://github.com/openai/chatkit-python/pull/141) ·
[Turnspan fix](https://github.com/michaelgiraldo/chatkit-python/commit/2658cc5)

## December 1, 2026 follow-up

The November 19 review used upstream commit `dacc133` and covered the open
issues and pull requests at that time. The local upstream reference still
pointed to that commit at the start of the December 1 audit. After fetching
upstream, we compared `dacc133` with `abcac0a`, the commit released as
ChatKit 1.6.6.
[Upstream comparison](https://github.com/openai/chatkit-python/compare/dacc133c280b39b9334d06ea73f0f1c199e59927...abcac0a99aa22e936f24d14d80ddb630f2c1ee3e)

PR #143 was the only new merge to upstream `main` in that range. It opened
and merged on December 1 Pacific time. Turnspan 11 merges the upstream
`v1.6.6` tag and applies the attachment deletion fix through Turnspan's
separate metadata store.
[Upstream PR #143](https://github.com/openai/chatkit-python/pull/143) ·
[ChatKit 1.6.6](https://github.com/openai/chatkit-python/releases/tag/v1.6.6)

## Turnspan 2 audit

This November 19, 2026 snapshot covers all open issues and pull requests in
OpenAI's ChatKit Python repository. We checked them against Turnspan 2
(`1.6.5+turnspan.2`, commit `4c7ba49`) on Python 3.14. The release CI passed
164 tests. The table also counts fixes verified
on the maintained Python 3.14 branch and included in Turnspan 3.
[Open issues](https://github.com/openai/chatkit-python/issues) ·
[Open pull requests](https://github.com/openai/chatkit-python/pulls) ·
[Turnspan 2 release](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.2) ·
[Release CI](https://github.com/michaelgiraldo/chatkit-python/actions/runs/44643617666)

| Decision | Issues | PRs | Entries | Distinct topics |
| --- | ---: | ---: | ---: | ---: |
| Resolved on Turnspan | 5 | 13 | 18 | 13 |
| Deferred | 2 | 1 | 3 | 3 |
| Reviewed, no fix needed | 4 | 1 | 5 | 5 |
| **Total reviewed** | **11** | **15** | **26** | **21** |

The maintained branch resolves **18 of 26 entries (69%)** across **13 of 21
topics (62%)**. Turnspan 2 shipped fixes for 15 entries across 11 topics.
Turnspan 3 includes the test collection and web-search progress fixes.
Entries count individual GitHub reports and patches. Topics count each
underlying behavior once. The fixed count includes code, docs, and tooling
changes that fully address the reported need.

## Resolved in Turnspan 2

| Topic | What we verified and shipped |
| --- | --- |
| Stream cleanup after disconnect | In the early-close reproduction, upstream left a pending stream read and Turnspan cleaned it up. The HTTP regression also verifies that the partial reply reloads and the thread accepts a new turn. [Issue #138](https://github.com/openai/chatkit-python/issues/138) · [PR #133](https://github.com/openai/chatkit-python/pull/133) · [Cleanup](https://github.com/michaelgiraldo/chatkit-python/commit/f2c64cc) · [HTTP regression](https://github.com/michaelgiraldo/chatkit-python/commit/c1494e3) |
| Distinct Chat Completions reply IDs | Two replies keep separate IDs from streaming through thread reload. The Responses path preserves the IDs supplied by OpenAI. [Issue #36](https://github.com/openai/chatkit-python/issues/36) · [PR #128](https://github.com/openai/chatkit-python/pull/128) · [Fix and tests](https://github.com/michaelgiraldo/chatkit-python/commit/8e18276) |
| ListView inside a Card | Both PRs address the same missing widget type. The release preserves typed rows and click actions through serialization. We also rendered the nested list, clicked a row, and reloaded the thread in a browser. [Issue #47](https://github.com/openai/chatkit-python/issues/47) · [PR #46](https://github.com/openai/chatkit-python/pull/46) · [PR #137](https://github.com/openai/chatkit-python/pull/137) · [Fix and test](https://github.com/michaelgiraldo/chatkit-python/commit/c581f98) |
| Streamed citations | The converter accepts the SDK's dictionary-shaped citation payloads. A regression verifies that an empty citation is skipped and the next valid citation still arrives. [PR #129](https://github.com/openai/chatkit-python/pull/129) · [Citation conversion](https://github.com/michaelgiraldo/chatkit-python/commit/c650ce6) · [Empty citation regression](https://github.com/michaelgiraldo/chatkit-python/commit/785cca6) |
| Text updates without component IDs | Tests confirm that text appended to static and dynamic widgets without IDs reaches the client through a replacement update. [PR #132](https://github.com/openai/chatkit-python/pull/132) · [Fix and tests](https://github.com/michaelgiraldo/chatkit-python/commit/ee764e4) |
| Added or removed widget properties | Tests confirm that both added and removed dynamic properties produce a replacement with the correct widget data. [PR #134](https://github.com/openai/chatkit-python/pull/134) · [Fix and tests](https://github.com/michaelgiraldo/chatkit-python/commit/362b1e3) |
| Equal workflow tasks get distinct positions | Appending a task uses its new position even when an earlier task has the same title and content. Tests cover equal and different tasks. [PR #135](https://github.com/openai/chatkit-python/pull/135) · [Fix and tests](https://github.com/michaelgiraldo/chatkit-python/commit/b328f9b) |
| Agents SDK header overrides | Removing automatic User-Agent tagging eliminated Turnspan's temporary override. Tests checked the SDK default header on Responses and an app-configured header on Chat Completions. [PR #136](https://github.com/openai/chatkit-python/pull/136) · [Removal and tests](https://github.com/michaelgiraldo/chatkit-python/commit/58f57af) |
| Quickstart backend verification | The quickstart now includes a curl smoke test. We ran its request against the documented FastAPI backend without an API key and got a completed event containing `Hello, world!`. [PR #118](https://github.com/openai/chatkit-python/pull/118) · [Turnspan 2 quickstart smoke test](https://github.com/michaelgiraldo/chatkit-python/blob/4c7ba491e885fedf5c8cb97aa0546770e0f64e15/docs/quickstart.md#verify-your-backend) · [Docs change](https://github.com/michaelgiraldo/chatkit-python/commit/1c0b0a2) |
| Structured output persistence | The guide shows how to save structured tool results after a successful stream, with an upsert keyed to the thread and user message. A scripted Agents SDK run exercised a successful save and verified that a failed turn skips it. [Issue #120](https://github.com/openai/chatkit-python/issues/120) · [Persistence example](https://github.com/michaelgiraldo/chatkit-python/blob/4c7ba491e885fedf5c8cb97aa0546770e0f64e15/docs/guides/respond-to-user-message.md#save-structured-tool-results-after-a-turn) |
| GitHub Actions setup-uv update | The PR proposes setup-uv v7. Turnspan 2 pinned v10.3.3 by commit and passed CI. The maintained branch builds and publishes docs from the CI workflow. [PR #84](https://github.com/openai/chatkit-python/pull/84) · [Workflow pins](https://github.com/michaelgiraldo/chatkit-python/commit/59aff6e) |

## Resolved after Turnspan 2

| Topic | What we verified on the Python 3.14 branch |
| --- | --- |
| Test imports in a clean checkout | **Fixed.** Shared server and stream helpers live in `tests/helpers/`, and plain `pytest` defaults to `importlib` mode. All nine test modules collected individually, and CI passed all 164 tests. Turnspan 2 had already removed the private Agents SDK sentinel import. Thanks to Mark Zhang for reporting the import problem. [PR #122](https://github.com/openai/chatkit-python/pull/122) · [Test setup](https://github.com/michaelgiraldo/chatkit-python/commit/92a1696934836e72469d94e858ee322b58f0415c) · [Passing CI run](https://github.com/michaelgiraldo/chatkit-python/actions/runs/44663927249) · [Fixture cleanup](https://github.com/michaelgiraldo/chatkit-python/commit/58f57af) |
| Web-search progress | **Fixed.** Each Responses search keeps its own task and completion state by provider item ID. The regressions exercise overlapping searches, cancellation, and final citations. Chrome replay with synthetic Responses events verified independent progress and completion, a working Stop button, and the final citation inline and in the Sources drawer. Thanks to Francis Poisson-Gagnon for the report and proposed patch. [Issue #28](https://github.com/openai/chatkit-python/issues/28) · [PR #29](https://github.com/openai/chatkit-python/pull/29) |

## Deferred

| Topic | What we verified and why it is deferred |
| --- | --- |
| Mypy checks on the SDK source | At the November audit, mypy 2.4.1 reported 27 errors in three source files on Python 3.14. A smoke check importing public types from the installed wheel and the supported Pyright check both passed. Revisit if an app demonstrates a typing blocker or Turnspan adopts mypy as a supported checker. [PR #7](https://github.com/openai/chatkit-python/pull/7) |
| Large inline PDF persistence | The mocked transport captured an inline PDF in a request to `/v1/responses` and zero Files API requests. The hosted service's storage behavior and the reported size threshold still need verification on the Responses API side. [Issue #109](https://github.com/openai/chatkit-python/issues/109) |
| Report without a ChatKit reproduction | The report provides no ChatKit behavior or reproduction steps to test. Upstream issue #130 is no longer publicly available. Revisit when an example identifies a failing SDK operation. |

## Reviewed, no fix needed

| Topic | What we verified and why Turnspan needs no change |
| --- | --- |
| Node.js and TypeScript backend | The issue requests a separate server SDK. The maintainer's reply discusses an official Node backend and community ports. Turnspan maintains the Python server SDK. [Issue #5 and maintainer reply](https://github.com/openai/chatkit-python/issues/5#issuecomment-3514151795) |
| Custom browser components | The maintainer's reply identifies browser rendering as the area that would need support for custom UI. Any Python-side schema change would need a supported renderer contract first. [Issue #53 and maintainer reply](https://github.com/openai/chatkit-python/issues/53#issuecomment-3514071827) |
| Citation formatting in hosted Agent Builder | The reporter confirmed that the problem occurs in hosted Agent Builder. Turnspan's self-hosted citation fix addresses the SDK stream described in PR #129. [Issue #124 and reporter clarification](https://github.com/openai/chatkit-python/issues/124#issuecomment-4330017494) |
| OpenAI maintenance status and roadmap | This is a question for the maintainers of the original repo. Turnspan can publish its own release and triage status. The issue describes no SDK behavior to change. [Issue #139](https://github.com/openai/chatkit-python/issues/139) |

### PR #21 — API reference URLs and Pylint

**Reviewed in Turnspan 2.** That release served its Python modules under
`/api/chatkit/`, matching the upstream reference and its own guide links.
The [current Turnspan API reference](api/turnspan/index.md) documents the
new `turnspan` package.
The PR proposes moving the generated pages to `/chatkit/chatkit/`. Its
separate Pylint workflow targets Python 3.8–3.10, below Turnspan's Python 3.14
baseline.
[PR #21 diff](https://github.com/openai/chatkit-python/pull/21/files) ·
[Published API reference](https://openai.github.io/chatkit-python/api/chatkit/)

We ran `mkdocs build --strict` in two clean copies of Turnspan 2 (`4c7ba49`).
The release passed with zero build warnings. Applying only the proposed URL
change moved generated pages such as `server/` to the new path. The sidebar and
guide links still pointed to the old paths. The strict build failed with
45 warnings. PR #21 is excluded from the fixed count.
