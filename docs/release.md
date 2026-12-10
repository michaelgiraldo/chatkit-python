# Releases and changelog

The [latest published Turnspan release](https://github.com/michaelgiraldo/chatkit-python/releases/latest)
includes the verified wheel, its installation command, and migration notes.
This changelog follows the source checkout and can include an upcoming version.

Turnspan keeps the upstream ChatKit version and increments the
`+turnspan.N` suffix for each fork release. Both projects use the distribution
name `openai-chatkit`. Turnspan publishes its wheels on GitHub. The package on
PyPI comes from [upstream ChatKit](https://github.com/openai/chatkit-python/releases).

For maintainers, see [Verify and publish a release](#verify-and-publish-a-release).

## Turnspan 15 (`1.6.6+turnspan.15`)

Turnspan 15 runs an Agents SDK agent directly behind the ChatKit browser.
The Python API moves to `turnspan`. A follow-up can use the result of an
earlier tool call even if the browser showed only a short acknowledgement.
A retry restores the model history that preceded the selected message.

### Upgrading from Turnspan 14

#### Install Turnspan and construct the server

Rebuild the app environment with the Turnspan 15 wheel. Keep the distribution
name `openai-chatkit` and remove the `agents` and `openai` extras.
The base wheel requires both Agents SDK 0.27 and the OpenAI Python SDK.
Retain the extras your app uses, such as `fastapi`, `sqlite`, or `templates`.
Your existing ChatKit browser can use the same authenticated endpoint.

Turnspan 14 bound a responder to the store. This example uses the app's
configured `agent`, `store`, and SDK `run_config`.

```python
from chatkit.agents import AgentResponder
from chatkit.server import ChatKitServer

responder = AgentResponder(agent, run_config=run_config)
server = ChatKitServer(store, responder=responder.bind(store))
```

Turnspan 15 takes the same configuration directly.

```python
from turnspan import Server

server = Server(agent, store=store, run_config=run_config)
```

Update the rest of the app's imports, including `AgentContext` from
`turnspan.agents` and `process_request` from `turnspan.fastapi`. Port custom
response generators to agent tools or widget action handlers. A function
tool can emit progress through `ctx.context.emit`. Register app-side checks,
widget actions and turn completion on the server. For output that must pass
review before any text reaches the browser, select `delivery="reviewed_text"`.
[Runnable model example](examples/model_quickstart.py) ·
[Agent server guide](guides/respond-to-user-message.md)

#### Migrate existing threads

Finish or expire pending reviews, browser tool calls, and forms on Turnspan
14. Stop all old writers and take a consistent backup. Rehearse the upgrade on a copy before opening the production database
with Turnspan 15. The packaged SQLite store upgrades schema version 1 to 2
when constructed. Existing threads and display items remain readable.
Their first new message starts fresh model history. A retry of a pre-upgrade
message starts with that selected message. Earlier private tool results
cannot be recovered from the visible transcript. Verify all three behaviors
on the copy and restart a worker before testing a follow-up.
[Model memory and upgrades](concepts/model-memory.md#storage-and-upgrades)

#### Port a custom store

Implement `load_model_history`, `stage_model_exchange`, and
`commit_model_reply`. Save the final browser reply and its private exchange
in one transaction. Scope them to the
authenticated owner, save each new message's original parent for retry,
and delete private history with the thread. For apps with browser tools or
forms, record the accepted successor so repeating the same submission can
recover it. For durable widget actions, check the widget revision before
replacing it. Exercise the store checks with two owners and independent
connections to a disposable database.
[Store contracts and checks](guides/respond-to-user-message.md#implement-your-chatkit-data-store)

#### Choose IDs and a memory policy

Use Turnspan's public item IDs when an app needs to address an item in the
browser. Provider response IDs identify model history. Keep the default local
history for reviewed text, output guardrails, or filtered handoffs. For an app
that permits provider storage and uses a compatible OpenAI Responses model,
`memory="responses"` lets follow-ups reference a stored response ID.
[Model memory options](concepts/model-memory.md#continue-from-an-openai-responses-id)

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

1. **Configure checks on new messages.** Replace a
   `ChatKitServer.prepare_user_message` override with an async callback
   passed as `prepare_user_message=` to `ChatKitServer`. Keep the callback's
   thread, proposed message, and authenticated request context parameters.
   Return the accepted message with its original identity and attachment
   IDs. Raise `InvalidOperationError` to reject input before saving it,
   binding attachments, or starting inference. Use this callback for
   policy decisions that should keep rejected messages out of subsequent
   model history. Existing messages, retries, and continuations use stored
   input. [Pre-save message checks](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/guides/respond-to-user-message.md#prepare-new-messages-before-saving-them)
2. **Submit decisions by review ID.** Read IDs with
   `store.load_pending_approval(thread_id, turn_id, context)`. Pass one
   boolean for each returned ID to `server.approve` or
   `server.resume_approval`. On custom stores, persist the complete new
   `ApprovalCheckpoint` and return `pending_review_ids` in their stored
   order. The checkpoint's SDK payload and binding belong in private
   storage. Complete or expire pending reviews on Turnspan 13 before
   upgrading. Existing review records use the earlier call-ID format.
   [Tool approval flow](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/guides/respond-to-user-message.md#pause-for-tool-approval)
3. **Refresh your app's lockfile.** The `agents` extra requires
   `openai-agents>=0.27.0,<0.28`. Update any 0.26 application pin, install
   the verified Turnspan wheel, and re-lock the app. Run a pause and resume
   in both delivery modes your app uses.
   [Agents SDK 0.27.0 release](https://github.com/openai/openai-agents-python/releases/tag/v0.27.0)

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

1. **Set up the server and actions.** Pass `responder=` to `ChatKitServer`
   or keep a subclass that overrides `respond`. If your app uses the Agents
   SDK, install the `agents` extra and pass `AgentResponder(agent).bind(store)`
   as the responder. Register widget actions by name in `stream_actions`
   or `sync_actions` in place of the `action()` and `sync_action()` overrides.
   A streaming handler receives a `Turn` whose input is a `WidgetActionTurn`.
   Review `on_turn_finished` hooks for widget turns. Register callbacks with
   `feedback=` and `transcriber=` for those optional features. Pass the
   active `Turn` directly to `server.update_thread(turn, patch)`.
   [Server setup](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/respond-to-user-message.md#build-and-run-your-chatkit-server) ·
   [Widget actions](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/concepts/actions.md#server-handled-actions)
2. **Upgrade conversation storage.** Install the `sqlite` extra to use
   `SQLiteThreadStore` from `chatkit.sqlite`. For an existing database, back it
   up and check the migration against a copy. Initialization upgrades the
   earlier Turnspan SQLite reference schema. For custom stores, update
   `ThreadStore` and run `check_thread_store` against a disposable database.
   Opt into the checks for optional forms, retries, or thread deletion if
   your app supports them. Accept the `verified_attachments=()` keyword in
   `begin_turn`, including for a text-only store. New threads enter through
   `begin_turn(..., create_thread=...)`. Remove the `save_thread` store hook.
   Replace browser-tool completion through
   `claim_pending_item` with `claim_client_tool`. Resolve or expire pending
   callbacks in the older continuation format before upgrading. The store
   uses saved pending input to decide whether a finishing turn stays waiting
   and must reject writes from a turn that has lost ownership.
   [Packaged SQLite](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/respond-to-user-message.md#use-the-packaged-sqlite-store) ·
   [Store checks](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/respond-to-user-message.md#check-your-apps-store) ·
   [Browser-tool storage](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/respond-to-user-message.md#implement-the-client-tool-lifecycle)
3. **Migrate attachments if enabled.** Replace `AttachmentStores` and its
   separate metadata adapter with `AttachmentService(files=...)` and
   `AttachmentRecordStore` on the conversation store. Keep the app's own
   reference to the file adapter for upload and preview routes. Implement
   `AttachmentFileStore` and migrate any records kept in a separate metadata
   store into owner-scoped conversation records. For direct uploads, call
   `register_uploaded_attachment` after writing the bytes. For two-phase
   uploads, supply a `prepare_upload` callback returning a `PreparedUpload`
   with the upload target. The FastAPI adapter returns HTTP 422 if a direct
   configuration receives a two-phase create request. The runtime verifies
   uploaded bytes and admits the message and its attachment bindings in one
   store transaction.
   [Attachment setup](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/accept-rich-user-input.md#configure-an-upload-strategy)
4. **Update continuations and outputs.** For reviewed approvals, call
   `approve` to save the decisions and create a successor. Repeated identical
   reviews return the same successor ID and its current state. Open the
   stream with `continue_approval` while the successor is accepted. An
   accepted successor whose stream has never started can be reopened after
   restart. The default `AgentResponder` handles model continuation for saved
   approvals and browser callbacks. `resume_approval` saves a review and opens
   its stream in one call. Resolve or expire legacy `save_approval_checkpoint`
   records before switching to `ApprovalThreadStore`. In a custom Agents
   responder, pass `**prepare_client_tool_run(turn.input)` to the SDK runner in
   place of `client_tool_continuation_input`. Use the `openai` extra for the
   standalone OpenAI input converter. Apps can yield `TextReply`, `ShowWidget`,
   and `ReplaceWidget` to let the server manage item IDs and persistence.
   Pass typed components to widget builders and use the canonical widget
   models for JSON trees with extension fields. Exported `.widget` templates
   remain supported. `Action.create` stores the JSON value produced by the
   declared payload schema and its serializers.
   [Reviewed approvals](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/respond-to-user-message.md#pause-for-tool-approval) ·
   [Widget builders](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/build-interactive-responses-with-widgets.md)
5. **Update HTTP integration.** The FastAPI helpers `process_request` and
   `process_operation` own SSE delivery and disconnect cleanup. Remove
   `streaming_response=` from their calls. Custom routes can call
   `server.process` and wrap a `StreamingResult` in a
   `ChatKitStreamingResponse` subclass. Override `stream_events` in place of
   `_stream_frames`. Encode immediate replies with `encode_message`. In your
   own transport, consume the stream inside `async with result`, cancel
   and await an active reader before closing from a separate task, and read
   `result.final_state` after the stream ends or closes. Custom transports
   can use `BrowserReply` in place of `ImmediateResult` and import
   `EmptyResult`, `encode_message`, and `encode_sse` from `chatkit.protocol`.
   Python callers can call `server.execute(operation, context)` to submit
   typed operations. Install Uvicorn in the app that serves HTTP.
   [Custom HTTP delivery](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/guides/prepare-your-app-for-production.md#own-custom-http-delivery) ·
   [Closing a stream](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/concepts/thread-stream-events.md#closing-a-stream)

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

Update the backend source pin and refresh your app's dependency lock. Python
3.14 remains the minimum. You can keep your existing ChatKit browser component.
Check the rows that apply to your backend.

| If your app uses… | What to change or verify |
| --- | --- |
| A custom thread store | For browser reads (`include_hidden=False`), filter server-only items and ineligible pending browser tools **before** applying the cursor and limit. Compute `after` and `has_more` from visible items. Turnspan now rejects a page containing either hidden context type. Apply the same rule if your responder supplies paginated thread snapshots. [Store guide](https://github.com/michaelgiraldo/chatkit-python/blob/1680fed58b24021581622edd5c75073eb0194ca7/docs/guides/respond-to-user-message.md#implement-your-chatkit-data-store) |
| Forms | Record which turn issued the form. In the same transaction that claims it, raise `ConflictError` and leave it pending if a different turn is `ACCEPTED` or `RUNNING`. This prevents an old form submission from interrupting a newer reply. [SQLite example](https://github.com/michaelgiraldo/chatkit-python/blob/c07c756cfcc7ad2b8a17ebf088f0e86657149daf/docs/examples/sqlite_thread_store.py) |
| Extra fields on `AgentContext` | Unknown constructor keywords now raise a validation error. Move request-scoped values into `request_context` or declare typed fields on a subclass. [App context guide](https://github.com/michaelgiraldo/chatkit-python/blob/1680fed58b24021581622edd5c75073eb0194ca7/docs/guides/pass-extra-app-context-to-your-model.md#send-app-context-with-each-request) |
| Agents SDK tools that pause for human approval | Implement `ChatKitServer.save_approval_checkpoint(thread, turn_id, checkpoint, context)`. Save the serialized run privately under the authenticated owner, thread, and turn. Forward `ApprovalRequired` if your responder filters events. A successful save puts the turn in `WAITING`. A missing hook or failed save produces `FAILED`. [Approval example](https://github.com/michaelgiraldo/chatkit-python/blob/1680fed58b24021581622edd5c75073eb0194ca7/docs/guides/respond-to-user-message.md#pause-for-tool-approval) |
| Store tests for browser tools | Run both `check_thread_store` and `check_client_tool_store`. The first now covers core storage and browser history. The second exercises browser tool callbacks. [Store test example](https://github.com/michaelgiraldo/chatkit-python/blob/1680fed58b24021581622edd5c75073eb0194ca7/docs/guides/respond-to-user-message.md#check-your-apps-store) |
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

## Verify and publish a release

### Prepare the candidate locally

Review [new upstream changes](upstream-status.md#review-new-upstream-changes).
Bump the fork suffix in `pyproject.toml`, run `uv lock`, and add a changelog
section for the exact version. Include migration steps for affected apps.

1. Run `make check` for formatting, lint, type checks, tests, and docs.
2. Run `make candidate-check` to exercise a wheel built from the working
   tree on Python 3.14 and 3.15.
3. Install Chromium with `make browser-install` and commit the candidate.
   Run `make release-check` to build from that commit and exercise the official
   ChatKit browser. Set `RELEASE_OUTPUT_DIR` to a new directory to keep the
   local wheel, manifest, and notes.

When changing the Agents SDK range, test the supported minimum and the newest
supported release. CI exercises the lockfile and the declared SDK minimums.
Use `make sdk-check AGENTS_VERSION=VERSION` for the integration tests or add
`FULL=1` for the complete suite.

### Verify the merged commit

Open a PR to `main`, wait for CI, and merge it. When CI passes on the
resulting commit on `main`, run **Verify Turnspan release** using its full
40-character SHA in place of `COMMIT_SHA`.

```sh
gh workflow run turnspan-release.yml --repo michaelgiraldo/chatkit-python \
  --ref main -f sha=COMMIT_SHA
```

The workflow builds one wheel from the verified commit and tests it on both
Python versions. Checks include imports, app routes, attachments, browser
tools, saved approvals, and restart and retry in the official browser. If the
release tag already points to a different commit, bump the version first.

### Publish the verified wheel

After verification passes, use its GitHub Actions run ID in place of
`RUN_ID`. Download the bundle into a fresh directory, then verify it against
the same SHA. The manifest records the source commit, passing CI run, wheel
digest, and SDK versions used by each Python consumer.

```sh
gh run download RUN_ID --repo michaelgiraldo/chatkit-python \
  -n turnspan-release-COMMIT_SHA -D verified
uv --no-config run --no-project --isolated --python 3.14 python scripts/check-release.py \
  --bundle verified --expected-sha COMMIT_SHA
```

Use the manifest's `tag` in place of `vPACKAGE_VERSION`. If the tag already
exists, confirm that it points to the verified commit. Attach the tested
wheel and manifest, and use the generated release notes. Those notes include
the hash-pinned install command and documentation links for the release.

```sh
gh release create vPACKAGE_VERSION verified/*.whl verified/turnspan-release.json \
  --repo michaelgiraldo/chatkit-python --target COMMIT_SHA \
  --notes-file verified/turnspan-release-notes.md --draft
```

Review the GitHub draft and publish it when ready.

### Update the stable install links

After publication, open a separate PR. Use the manifest's package version
(without the tag's leading `v`) in place of `PACKAGE_VERSION`.

```sh
make stable-install-write TURNSPAN_VERSION=PACKAGE_VERSION EXPECTED_SHA=COMMIT_SHA
make stable-install-check EXPECTED_SHA=COMMIT_SHA
```

These commands check the public tag and wheel digest. Commit the generated
stable record and README snippet.
Update the migration link below the stable install command in the README
and the instructions in the [pinning guide](guides/pin-the-fork.md). The docs
landing page includes the README’s stable install command and migration link.
