# Releases and changelog

Turnspan keeps the OpenAI ChatKit base version and increments the
`+turnspan.N` suffix for fork builds. Get published builds from
[Turnspan's GitHub releases](https://github.com/michaelgiraldo/chatkit-python/releases).
The `openai-chatkit` package on PyPI is published by the
[original OpenAI project](https://github.com/openai/chatkit-python/releases).

## Verify and publish a release

1. Review [new upstream changes](upstream-status.md#review-new-upstream-changes).
   Bump the fork suffix in `pyproject.toml`, regenerate `uv.lock` with
   `uv lock`, and move the release notes into a changelog section for the
   exact package version. Include migration instructions for apps.
   Run `make check`, then run `make candidate-check` to exercise a wheel from
   the working tree on Python 3.14 and 3.15. Commit the candidate and run
   `make release-check` to verify a wheel built from the exact commit at
   `HEAD`. Set `RELEASE_OUTPUT_DIR` to a new directory if you want to keep
   the local wheel, notes, and manifest.
2. Open a pull request to `main` and wait for PR CI to pass before merging.
   Wait for CI on the resulting commit on `main`, then run the
   **Verify Turnspan release** workflow with that full commit SHA. It checks
   the main-branch CI result, builds one wheel from that commit, and verifies
   its import profiles and installed behavior on both supported Python
   versions. The synthetic checks exercise the app routes, attachments,
   browser-tool continuations, and saved approvals. Set `browser=true` to
   also run the official ChatKit browser journey against that same wheel.
   If the release tag already points to a different commit, bump the version
   before verifying.

   ```sh
   gh workflow run turnspan-release.yml --ref main -f sha=COMMIT_SHA
   ```

3. Wait for verification to pass, then download the bundle from the exact
   workflow run. It contains the verified wheel, JSON manifest, and Markdown
   release notes. Check the bundle locally before creating the GitHub draft.
   Substitute the values from the manifest for `COMMIT_SHA` and `vPACKAGE_VERSION`.

   ```sh
   gh run download RUN_ID -n turnspan-release-COMMIT_SHA -D verified
   uv run --no-project python scripts/check-release.py --bundle verified --expected-sha COMMIT_SHA
   gh release create vPACKAGE_VERSION verified/*.whl verified/turnspan-release.json \
     --target COMMIT_SHA --notes-file verified/turnspan-release-notes.md --draft
   ```

   If the tag already exists, verify that it points to the tested commit.
   Review the draft and publish it when ready. Keep the wheel from the bundle
   as the release asset so users install the bytes the workflow exercised.

4. After publishing, generate the stable record and README install snippet
   from the published manifest. The docs landing page renders the same
   snippet. Commit the generated changes in a stable-link PR.

   ```sh
   make stable-install-write TURNSPAN_VERSION=PACKAGE_VERSION EXPECTED_SHA=COMMIT_SHA
   make stable-install-check EXPECTED_SHA=COMMIT_SHA
   ```

   Both commands confirm the public tag and wheel digest. The existing stable
   pin uses its verified source archive until a wheel release is published.

The manifest ties the source commit and wheel digest to the passing CI run
and records the resolved SDK versions for each Python consumer. The notes
include a hash-pinned installation command and links to docs at that commit.

When changing the Agents SDK range, test the supported minimum and the newest
supported release before publishing. CI tests the versions in `uv.lock` and
the declared SDK minimums. Use `make sdk-check AGENTS_VERSION=VERSION` for
focused adapter feedback, or add `FULL=1` to run the entire suite for that
SDK version pair.

## Unreleased

### Dependencies

- Refresh the documentation build to Zensical `0.1.6` and Zensical UI
  `0.0.45`.
- Pin the CI and release verifier to uv `0.13.13` and verify the download
  checksum. Allow local checks to select an installed Python through uv's
  interpreter preference.
- Use GitHub REST API version `2026-03-10` for release ancestry and CI
  verification.

### Upgrading from Turnspan 13

- **Server setup and calls.** Register named widget handlers with
  `stream_actions` or `sync_actions`. Replace the previous action switch in
  `respond` and the `sync_action` override. Pass callables with `feedback=`
  and `transcriber=` for those optional features. Use `TextReply`,
  `ShowWidget`, and `ReplaceWidget` to let the runtime generate item IDs,
  manage partial replies, and save the final result.
- **Storage.** Install the `sqlite` extra and import `SQLiteThreadStore` from
  `chatkit.sqlite`. It migrates databases created by the previous reference
  implementation at startup. Both quickstarts use this packaged store.
  Custom stores use `claim_client_tool` for one scoped transaction.
  The store determines whether a completed turn stays waiting from durable
  pending input.
- **Browser boundary.** The ChatKit browser uses the same JSON requests,
  replies, and SSE events. Python callers can execute typed commands with
  `server.execute(operation, context)`. HTTP integrations can keep passing
  browser requests to `process_request` or `process_operation`. The wire
  encoder accepts public reply and event models.
- **Approvals.** `approve` records decisions and an executable successor
  together. An identical resubmission returns the original successor ID and
  its current state. Call `continue_approval` while it is accepted. Starting
  it consumes the private continuation once. `resume_approval` combines
  acceptance and opening the stream. An unopened stream can be reopened
  after restart.
- **Supersession.** The server interrupts a local responder when a committed
  successor takes ownership. Stores still fence writes from other workers.
- **Attachments.** Configure `AttachmentService` and implement
  `AttachmentRecordStore` in the conversation store. Prepare a
  `PreparedUpload` with an explicit target for browser uploads, or call
  `register_uploaded_attachment` after a direct upload. Verify bytes before
  message admission, then write the message and attachment bindings together.
  Plan a data migration for records held in a separate metadata store.
- **OpenAI integration.** Install the `agents` extra for
  `AgentResponder(agent).bind(store)`. It loads scoped history and handles
  ordinary turns, browser callbacks, and saved approvals. Use the `openai`
  extra for the standalone OpenAI input converter. Resolve or expire
  pending callbacks in the older continuation format before upgrading.
- **Widgets.** Pass typed components to the widget builders. Use the
  canonical widget models for JSON trees containing extension fields. The
  exported `.widget` template format stays supported.

### Verification and releases

- The demo, model quickstart, and installed-wheel smoke app use the same
  example HTTP wiring. `make browser-check` exercises the official ChatKit
  browser against the installed wheel on Python 3.14 and 3.15. It covers a
  reply, widget action, stop, and history reload.
- Install Uvicorn in the host app when it serves HTTP. Turnspan's `fastapi`
  extra provides the transport adapter and its dependencies.
- Verify, publish, and pin the same wheel using the release bundle and its
  manifest.

## Turnspan 13 (`1.6.6+turnspan.13`)

### Upgrading from Turnspan 12

- **Breaking attachment access.** Replace reads of `server.attachments` with
  references to the file and metadata adapters held by your app. Pass them
  into the server with `attachments=AttachmentStores(files=..., metadata=...)`.
  [Attachment setup](guides/accept-rich-user-input.md#configure-an-upload-strategy)
- **Breaking two-phase upload capability.** Have file adapters that support
  `attachments.create` subclass `TwoPhaseAttachmentStore` and implement
  `create_attachment`. Direct upload adapters use `AttachmentStore`. A
  two-phase request sent to a direct-only adapter returns HTTP 422.
  [Attachment guide](guides/accept-rich-user-input.md#two-phase-upload)
- **Breaking streaming widget actions.** Move `action()` handling into
  `respond(turn)` and set `supports_streaming_actions = True` on the server
  subclass. For a `WidgetActionTurn`, read the action and optional widget
  from `turn.input.action` and `turn.input.sender`. Started widget turns call
  `on_turn_finished` after persistence or cleanup. Review finish hooks that
  branch on the input type and keep immediate actions in `sync_action`.
  [Widget actions](concepts/actions.md#server-handled-actions)
- **Breaking FastAPI response customization.** Remove `streaming_response=`
  from calls to `process_request` and `process_operation`. Both helpers own
  SSE delivery and disconnect cleanup. Custom routes can call
  `server.process` and return a `ChatKitStreamingResponse` subclass. Move
  overrides of `_stream_frames` to `stream_events` and yield typed events.
  [Custom HTTP delivery](guides/prepare-your-app-for-production.md#own-custom-http-delivery)
- **Stream ownership and persisted state.** Use `async with result` in a
  custom transport. Read `result.final_state` after the iterator ends or
  closes. Cancel and await an active read before closing from another task.
  [Closing a stream](concepts/thread-stream-events.md#closing-a-stream)
- **Optional thread store operations.** Stores can use the default unsupported
  handlers when structured input, retry, or thread deletion is unavailable.
  Use the corresponding flags on `check_thread_store` to run conformance
  checks for the supported operations against a disposable database.
  [Thread store guide](guides/respond-to-user-message.md#check-your-apps-store)
- **Typed widget action serialization.** `Action.create` stores the serialized
  JSON value in `ActionConfig.payload` using the declared action schema and
  serializers. Keep the typed model separately if your app needs to use it
  in Python. Check action handlers that depend on fields outside the declared
  payload type.
  [Widget actions](concepts/actions.md)

### Release checks

- Exercise real HTTP disconnects on Python 3.14 and 3.15 for user messages
  and streaming widget actions. Verify SQLite persistence and follow-up turns
  through the signed FastAPI route.
- Test attachments against the installed package on both Python versions.
  Verify that a two-phase create stores metadata in the configured metadata
  adapter and that a direct-only adapter returns HTTP 422 for that request.

## Turnspan 12 (`1.6.6+turnspan.12`)

### Upgrading from Turnspan 11

- **Breaking attachment setup.** Turnspan 12 removed the `attachment_store`
  and `attachment_metadata_store` server attributes and constructor keywords,
  including the second positional argument for the file store. Configure
  attachments with
  `attachments=AttachmentStores(files=file_store, metadata=metadata_store)`.
  Import `AttachmentStores` from `chatkit.store` and supply adapters
  implementing `AttachmentStore` and `AttachmentMetadataStore`.
  Apps with a metadata-only configuration need to supply the file adapter too.
  In Turnspan 12, an app can read `server.attachments.files` and
  `server.attachments.metadata` after checking that attachments are configured.
  Keeping references in the app also works. Use the authenticated request
  context in app-owned upload and preview routes.
  [Turnspan 12 attachment guide](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/guides/accept-rich-user-input.md#enable-attachments-in-the-client)
- **Browser tool callbacks.** Change callback-capable stores to subclass
  `ClientToolThreadStore` from `chatkit.store` and implement
  `register_client_tool_call`, `load_client_tool_invocation`,
  `load_client_tool_status`, and `cancel_client_tool_call`. Keep callback claims
  and continuation turn creation atomic in `claim_pending_item`. Run
  `check_client_tool_store` after migrating. Text and structured input use
  `ThreadStore` and its core store checks.
  [Callback lifecycle](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/guides/respond-to-user-message.md#implement-the-client-tool-lifecycle)
- **Typed widget actions.** `Action.create` validates outbound payloads against
  the declared type and uses the validated values in the browser configuration.
  Fix calls that raise Pydantic `ValidationError` and check handlers that depend
  on the previous payload shape. The factory accepts named aliases for a single
  string literal.
  [Turnspan 12 action guide](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/concepts/actions.md)
- **Custom FastAPI endpoints.** Use `ChatKitStreamingResponse.stream_events`
  to inspect or buffer typed events if your subclass previously overrode
  `_stream_frames`. Turnspan encodes those events as SSE. A custom response
  factory still owns stream cleanup. For endpoints that parse a request and
  apply their own policy, pass the resulting operation to `process_operation`.
  [Turnspan 12 request handling](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/guides/prepare-your-app-for-production.md#apply-app-request-policy-before-processing)

The minimum Python version is 3.14. Apps can reuse their existing thread and
attachment data and typed tool approval checkpoints. The `agents` extra
continues to accept OpenAI Python `>=3.57.0,<4` and Agents SDK
`>=0.26.2,<0.27`.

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
  [Model picker guide](guides/let-users-pick-tools-and-models.md#configure-the-model-picker-in-the-composer)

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
  package's types. [Candidate install guide](guides/pin-the-fork.md)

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
  [Approval migration](guides/respond-to-user-message.md#pause-for-tool-approval)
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
- The [production guide](guides/prepare-your-app-for-production.md) covers
  signed thread-list smoke tests and delayed and repeated retention events.

## Turnspan 7 (`1.6.5+turnspan.7`)

### Upgrading an app from Turnspan 6

Update the backend source pin and refresh your app's dependency lock. Python
3.14 remains the minimum. You can keep your existing ChatKit browser component.
Check the rows that apply to your backend.

| If your app uses… | What to change or verify |
| --- | --- |
| A custom thread store | For browser reads (`include_hidden=False`), filter server-only items and ineligible pending browser tools **before** applying the cursor and limit. Compute `after` and `has_more` from visible items. Turnspan now rejects a page containing either hidden context type. Apply the same rule if your responder supplies paginated thread snapshots. [Store guide](guides/respond-to-user-message.md#implement-your-chatkit-data-store) |
| Forms | Record which turn issued the form. In the same transaction that claims it, raise `ConflictError` and leave it pending if a different turn is `ACCEPTED` or `RUNNING`. This prevents an old form submission from interrupting a newer reply. [SQLite example](https://github.com/michaelgiraldo/chatkit-python/blob/c07c756cfcc7ad2b8a17ebf088f0e86657149daf/docs/examples/sqlite_thread_store.py) |
| Extra fields on `AgentContext` | Unknown constructor keywords now raise a validation error. Move request-scoped values into `request_context` or declare typed fields on a subclass. [App context guide](guides/pass-extra-app-context-to-your-model.md#send-app-context-with-each-request) |
| Agents SDK tools that pause for human approval | Implement `ChatKitServer.save_approval_checkpoint(thread, turn_id, checkpoint, context)`. Save the serialized run privately under the authenticated owner, thread, and turn. Forward `ApprovalRequired` if your responder filters events. A successful save puts the turn in `WAITING`. A missing hook or failed save produces `FAILED`. [Approval example](guides/respond-to-user-message.md#pause-for-tool-approval) |
| Store tests for browser tools | Run both `check_thread_store` and `check_client_tool_store`. The first now covers core storage and browser history. The second exercises browser tool callbacks. [Store test example](guides/respond-to-user-message.md#check-your-apps-store) |
| An import of `chatkit.widgets.MinMax` | Remove the import. If your app used this removed annotation for its own data, define the bounds type in your app. Chart JSON schemas are unchanged. |
| The `agents` extra | Allow `openai>=3.57.0,<4` in your app lock. The Agents SDK requirement remains `openai-agents>=0.25.0,<0.26`. Zensical 0.1.3 is a documentation build dependency. |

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
[Reviewed delivery guide](guides/respond-to-user-message.md#deliver-reviewed-text)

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
- The [browser tool guide](guides/update-client-during-response.md#call-client-tools-mid-inference)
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
- Added a [structured feedback example](guides/respond-to-user-message.md#save-structured-tool-results-after-a-turn)
  following an [upstream persistence question](https://github.com/openai/chatkit-python/issues/120).

## Turnspan 1 (`1.6.5+turnspan.1`)

- Established the Python 3.14 baseline and improved stream cleanup, widget
  updates, workflow task indexes, and streamed citation handling.

[OpenAI ChatKit release history](https://github.com/openai/chatkit-python/releases)
