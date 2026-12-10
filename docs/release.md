# Changelog

The [latest published Turnspan release](https://github.com/michaelgiraldo/chatkit-python/releases/latest)
includes the verified wheel, its installation command, and migration notes.
This changelog follows the source checkout and can include an upcoming version.

Turnspan keeps the upstream ChatKit version and increments the
`+turnspan.N` suffix for each fork release. Both projects use the distribution
name `openai-chatkit`. Turnspan publishes its wheels on GitHub. The package on
PyPI comes from [upstream ChatKit](https://github.com/openai/chatkit-python/releases).

## Turnspan 15 (`1.6.6+turnspan.15`)

Turnspan 15 runs an Agents SDK agent directly behind the ChatKit browser.
The Python API moves to `turnspan`. A follow-up can use the result of an
earlier tool call even if the browser showed only a short acknowledgement.
A retry restores the model history that preceded the selected message.

### Upgrading from Turnspan 14

Port the Python imports and server constructor, then rehearse the database
upgrade before switching writers. [Migrate from Turnspan 14 to 15](migrations/14-to-15.md)

### Streaming and turn outcomes

- If a model or guardrail fails, the turn records `FAILED` even when the
  browser closes immediately after receiving the error. Monitoring and
  completion hooks can distinguish it from a visitor pressing Stop.
  If the store cannot confirm the final state, the stream leaves it unknown.
- Cancelling a streaming turn preserves visible partial text without saving
  a hidden cancellation instruction. The next model run reads the last
  committed exchange.
- Queued workflow events preserve the task state at emission. The browser
  sees tasks arrive and update in order even when a tool publishes several
  changes before the stream consumes them.

### Error reporting and recovery

- Failure records on the `turnspan` logger identify the operation, exception
  class, and turn ID when available. Expected request conflicts keep their
  existing HTTP status codes. Completion hooks receive the outcome confirmed
  by storage. If a worker fails during cancellation, Turnspan preserves the
  original cancellation and logs the failing operation without its exception
  text. An internally cancelled Agents SDK run records a failure. A valid
  empty reply completes. [Operator guide](guides/prepare-your-app-for-production.md#monitor-your-chatkit-endpoint)
- When a streaming guardrail rejects output, Turnspan retracts that run's
  thread items before sending removal events. SQLite removes the batch in one
  transaction. Custom stores can override `delete_thread_items` for the same
  guarantee. A visitor may already have seen streamed content. Choose
  `delivery="reviewed_text"` to withhold candidate output until guardrails pass.
- Client effects accept JSON data with finite numbers. Convert native Python
  objects to JSON values before constructing a `ClientEffectEvent`.
  [Client effects](guides/update-client-during-response.md#stream-a-client-effect-from-your-server)
- Thread and item listings reject negative page sizes during validation.
  Zero and an omitted limit still select the default page size.

## Turnspan 14 (`1.6.6+turnspan.14`)

Turnspan 14 makes pre-save user message checks available through the server
constructor and gives each pending tool approval its own review ID.

### Upgrading from Turnspan 13

Update the message preparation callback and pending approval IDs.
[Published Turnspan 14 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/release.md#upgrading-from-turnspan-13)

### Dependencies and release checks

- Refresh the lock to FastAPI `0.166.0` and platformdirs `4.14.10`.
- Disable persisted checkout credentials in the test workflows.
- Exercise pre-save message rejection and nested approvals with repeated
  provider call IDs against the installed wheel on Python 3.14 and 3.15.
  The approval checks open a fresh SQLite store before reviewing each run
  and verify both streaming and reviewed-text delivery.

## Turnspan 13 (`1.6.6+turnspan.13`)

Turnspan 13 packages a SQLite conversation store and an Agents SDK responder.
It makes upload admission, browser-tool callbacks, and reviewed approval
continuations durable. Existing ChatKit browser apps use the same JSON
requests, replies, and SSE events.

### Upgrading from Turnspan 12

Port server setup, attachment storage, and durable tool interactions.
[Published Turnspan 13 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/release.md#upgrading-from-turnspan-12)

### Dependencies and examples

- Refresh the docs stack to Zensical `0.1.6` and Zensical UI `0.0.45`.
- Pin CI and release verification to uv `0.13.13` and verify its download
  checksum. Local checks can select an installed Python through uv's
  interpreter preference. Use GitHub REST API version `2026-03-10` for
  release ancestry and CI verification.
- Update quickstart guidance for ChatKit JS `1.9.0` and ChatKit React `1.6.1`.
  Show GPT-Image 2.6 Flare in the app's Responses image-generation example.
  [Browser quickstart](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/quickstart.md) ·
  [Image generation](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/stream-generated-images.md)

### Release checks

- Verify the installed wheel on Python 3.14 and 3.15. The checks cover real
  HTTP disconnects, scoped persistence, direct and two-phase uploads,
  browser-tool continuations, and saved approvals.
- Exercise a reply, widget action, stop, and saved history reload with the
  official ChatKit browser using `make browser-check` and Playwright `1.65.3`.
- Verify, publish, and pin the same wheel using the release bundle and its
  manifest.

## Turnspan 12 (`1.6.6+turnspan.12`)

### Upgrading from Turnspan 11

Update attachment configuration, browser callbacks, widget actions, and HTTP streaming.
[Published Turnspan 12 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/release.md#upgrading-from-turnspan-11)

### Runtime and examples

- **Server and Agents internals.** Isolate turn outcomes, event delivery,
  and Agents checkpoint handling. The in-memory and SQLite examples share
  the turn state transition rule.
- **SQLite reference store.** Run database operations in worker threads so
  a busy SQLite connection leaves the async server available. Explicitly
  select the transaction mode used by the example's foreign-key checks
  and turn writes. Read each cursor and its page in one snapshot. If a
  request is cancelled after accepting a turn and before streaming starts,
  record that turn as abandoned. The example uses AnyIO, included in the
  `fastapi` extra. [Turnspan 12 SQLite example](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/guides/respond-to-user-message.md#use-the-file-backed-sqlite-example)
- **Stream diagnostics.** See named HTTP and browser callback tasks in
  Python 3.14's asyncio task graphs when debugging a local stream.
- **Model examples.** The Agents quickstart configures GPT-6.2 Sol. The model
  picker example shows how an app can offer GPT-6.2 Sol and default to
  GPT-6 Luna. The app sets the available models and its default.
  [Model picker guide](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/guides/let-users-pick-tools-and-models.md#configure-the-model-picker-in-the-composer)

### Dependencies and verification

- **Dependency lock.** Update OpenAI Python to `3.66.0`, FastAPI to `0.165.2`,
  Uvicorn to `0.56.0`, HTTPX2 and HTTPCore2 to `2.18.1`, cryptography to
  `51.0.1`, idna to `3.21`, OpenTelemetry API to `1.46.1`, and Zensical to
  `0.1.5`.
- **CI and releases.** Update the `setup-uv` action to `10.4.2`. Run the
  minimum SDK checks and verify fresh release installs on Python 3.14 and 3.15.
  The manual free-threaded Python 3.14 workflow checks the full suite with
  the GIL disabled.
- **Local verification.** Build and test a wheel from the working tree with
  `make candidate-check`. Run a signed app smoke test using SQLite and
  exercise the model-backed quickstart with mocked provider traffic.
  `make wheel-check` also works in a fresh checkout and checks the installed
  package's types. [Candidate install guide](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/guides/pin-the-fork.md)

## Turnspan 11 (`1.6.6+turnspan.11`)

- **Attachment deletion.** Turnspan resolves the attachment in the caller's
  authenticated request context before deleting its contents or metadata.
  If your app uses custom attachment stores, scope metadata lookup and deletion
  to that context.
  [Attachment access control](https://github.com/michaelgiraldo/chatkit-python/blob/fe0844381e373a10f39bc781c2d6b663ae5531f6/docs/guides/accept-rich-user-input.md#enforce-attachment-access-control) ·
  [ChatKit 1.6.6](https://github.com/openai/chatkit-python/releases/tag/v1.6.6)
- **Agents SDK.** The `agents` extra requires `openai-agents>=0.26.2,<0.27`.
  Refresh your app's lockfile to pick up the per-call approval decision fix.
  Agents SDK 0.26.2 can resume typed Turnspan checkpoints saved by 0.26.1.
  For a rolling deployment, upgrade all workers that resume approvals before
  allowing 0.26.2 to write new checkpoints in schema 1.26.
  [Agents SDK 0.26.2 release notes](https://github.com/openai/openai-agents-python/releases/tag/v0.26.2)
- Lock OpenAI Python to `3.62.0`, OpenTelemetry API to `1.45.3`, and
  cryptography to `51.0.0`, whose wheels bundle OpenSSL `4.1.1`.
- Run the test suite on Python 3.15 in CI alongside the Python 3.14 checks.

## Turnspan 10 (`1.6.5+turnspan.10`)

- **Breaking tool approval API.** Update your `save_approval_checkpoint` hook
  to store an `ApprovalCheckpoint` record privately, then use
  `resume_agent_response` to apply decisions and stream the reply. Resumed
  runs inherit the original streaming or reviewed delivery mode. Resolve or
  expire pending approvals saved as raw Agents SDK state before deploying.
  [Approval migration](https://github.com/michaelgiraldo/chatkit-python/blob/505b91b35bf76cf2d6a9350c213a4dd50d95bfe8/docs/guides/respond-to-user-message.md#pause-for-tool-approval)
- Lock Agents SDK to `0.26.1` within the supported range `>=0.26.0,<0.27`.
- Lock Uvicorn to `0.55.0` and HTTPX2 and HTTPCore2 to `2.17.0`.

## Turnspan 9 (`1.6.5+turnspan.9`)

This is a dependency refresh. App dependency ranges, Python 3.14 minimum,
browser protocol, and thread-store contracts are unchanged from Turnspan 8.

- Update the locked [OpenAI Python SDK](https://github.com/openai/openai-python/releases/tag/v3.60.0)
  from 3.57.0 to 3.60.0. The declared range stays `>=3.57.0,<4`.
  The Agents SDK stays at 0.26.0 (`>=0.26.0,<0.27`).
- Update [Zensical](https://github.com/zensical/zensical/releases/tag/v0.1.4)
  to 0.1.4 and refresh Certifi, charset-normalizer, Markdown, packaging,
  platformdirs, PyMdown Extensions, PyYAML, sse-starlette, watchdog, and
  Zensical UI in the lock.
- Update the pinned [setup-uv action](https://github.com/astral-sh/setup-uv/releases/tag/v10.4.0)
  to 10.4.0. Checkout, Pages actions, and the upstream-only PyPI publisher
  were already current. The fork still publishes through GitHub Releases.
- Review the Pydantic core, FastAPI/Starlette/AnyIO/Uvicorn, Jinja2, setuptools,
  and test/type/lint tool requirements. No direct update was available for
  those packages within their existing requirements.
- The model adapter still uses the Responses and Chat Completions SDK types.
  No migration is needed for this release under the
  [OpenAI deprecation schedule](https://developers.openai.com/api/docs/deprecations).
  The demo loads the OpenAI-managed browser component instead of an npm
  dependency and uses Turnspan's own endpoint, not hosted Agent Builder.
- The OSV audit of the 73 locked dependencies found no known advisories on
  Linux, macOS, or Windows for Python 3.14. The SDK suite passed on Python
  3.14 and 3.15, and on the OpenAI Python 3.57.0 floor. The local browser
  demo also passed message, widget action, and history reload checks.

## Turnspan 8 (`1.6.5+turnspan.8`)

- **New Agents SDK baseline.** The `agents` extra requires
  `openai-agents>=0.26.0,<0.27`. If your app pins 0.25, update that pin and
  refresh your lock before adopting Turnspan 8. Run your streaming, history,
  and tool-approval checks against the new lock. The core install without the
  `agents` extra is unaffected. No browser or storage migration is required
  from Turnspan 7.
- `check_thread_store` and `check_client_tool_store` accept a `context_factory`
  for stores with mutable request context. Each simulated request can get fresh
  state for the same authenticated visitor. Existing callers can omit it.
- The [production guide](https://github.com/michaelgiraldo/chatkit-python/blob/1c4a4a1df2077436a797800401dd2a3155e94302/docs/guides/prepare-your-app-for-production.md) covers
  signed thread-list smoke tests and delayed and repeated retention events.

## Turnspan 7 (`1.6.5+turnspan.7`)

### Upgrading an app from Turnspan 6

Check store pagination, form submissions, responder milestones, and paused approvals.
[Published Turnspan 7 migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/1680fed58b24021581622edd5c75073eb0194ca7/docs/release.md#upgrading-an-app-from-turnspan-6)

### Streaming and thread history

- When a visitor leaves during a silent FastAPI stream, the server stops the
  producer. On ordinary streaming turns the partial reply survives reload, and
  the visitor can send another message.
- If a responder streams `Hi` and then finishes building that same message,
  the saved reply reads `Hi` once. Turnspan also isolates streamed citations
  and workflow tasks from subsequent edits the responder hasn't sent.
- Widget actions keep app and SDK hidden context out of browser replies.
  A private context update leaves an active progress display open while the
  agent continues working.
- When the app replays thread history, Turnspan sends assistant text as model
  input and keeps the recorded Responses phase, such as `commentary` or
  `final_answer`. Stores that serialize individual fields should round-trip
  the optional assistant `phase` to preserve this behavior.

### Optional reviewed replies

For an app that checks an answer before a visitor sees it, configure an Agents
SDK output guardrail and pass `delivery="reviewed_text"` to
`stream_agent_response`. The browser receives the approved final text in one
message. A rejection or disconnect during review keeps the candidate out of
the ChatKit transcript. Ordinary streaming remains the default for apps that
show intermediate events or use interactive browser tools.
[Reviewed delivery guide](https://github.com/michaelgiraldo/chatkit-python/blob/1680fed58b24021581622edd5c75073eb0194ca7/docs/guides/respond-to-user-message.md#deliver-reviewed-text)

## Turnspan 6 (`1.6.5+turnspan.6`)

- **Breaking store contract.** Every streaming response has a durable turn
  ID. Custom stores implement atomic turn ownership, fenced responder
  writes, and persisted milestones. Use a fresh schema for Turnspan 6.
  Streaming actions receive `turn_id`. Supply the current ID to
  `update_thread` and other direct responder writes.
- The server distinguishes a saved callback from responder start and
  completion. Closing a response before processing starts records
  `ABANDONED`. Started responders can report `SUPERSEDED` when a new
  request takes ownership.
- **Breaking Python and storage contract.** Browser tools publish a
  `ClientToolCallItem` containing display data. The server registers a
  separate `ClientToolInvocation` with model data and the turn linkage.
  Custom responders yield `ClientToolRequest` to register the pair.
  Pass the complete `ClientToolTurn` to
  `client_tool_continuation_input`. The ChatKit browser still sends the
  same callback envelope.
- Browser tools return the ID of the exact saved invocation. Each callback can
  complete once, and a newer turn can cancel a pending invocation.
- The Agents SDK adapter preserves the original model call and any sibling tool
  results. Choose local replay or OpenAI-managed Responses context when
  registering the tool.
- The [browser tool guide](https://github.com/michaelgiraldo/chatkit-python/blob/0d916c03ef8e48d4d77ddcc461431e1d6f7b8718/docs/guides/update-client-during-response.md#call-client-tools-mid-inference)
  documents the current callback, continuation, and storage contracts.

## Turnspan 5 (`1.6.5+turnspan.5`)

- Development milestone. `AgentContext` takes an explicit `resume_from` option
  for a saved display workflow. Use `None` for a fresh run.

## Turnspan 4 (`1.6.5+turnspan.4`)

- Development milestone. Added control over workflow history reads.

## Turnspan 3 (`1.6.5+turnspan.3`)

- Early published build. Added typed turns, explicit store operations, optional
  integrations, a FastAPI adapter, and a runnable local demo.
- Improved streamed and reloaded widgets. Image previews and web-search progress
  use provider item IDs. The web-search work builds on the
  [upstream report and proposed fix](https://github.com/openai/chatkit-python/pull/29).
- Added the durable SQLite example, custom-store checks, and generated docs.
  Thanks to Mark Zhang for the [test import report](https://github.com/openai/chatkit-python/pull/122).

## Turnspan 2 (`1.6.5+turnspan.2`)

- Fixed nested [ListView widgets](https://github.com/openai/chatkit-python/pull/137)
  and preserved distinct [Chat Completions message IDs](https://github.com/openai/chatkit-python/pull/128)
  across streaming and reload.
- Added a [structured feedback example](https://github.com/michaelgiraldo/chatkit-python/blob/4c7ba491e885fedf5c8cb97aa0546770e0f64e15/docs/guides/respond-to-user-message.md#save-structured-tool-results-after-a-turn)
  following an [upstream persistence question](https://github.com/openai/chatkit-python/issues/120).

## Turnspan 1 (`1.6.5+turnspan.1`)

- Established the Python 3.14 baseline and improved stream cleanup, widget
  updates, workflow task indexes, and streamed citation handling.

[OpenAI ChatKit release history](https://github.com/openai/chatkit-python/releases)
