# Changelog

Get verified wheels and release notes from
[Turnspan’s releases](https://github.com/michaelgiraldo/chatkit-python/releases).
Turnspan publishes wheels on GitHub. Starting at 20.0.0 the
distribution is `turnspan`. Versions through 19 used `openai-chatkit` with a
`+turnspan.N` suffix. The [upstream project](https://github.com/openai/chatkit-python)
maintains its own distribution on PyPI.

## Turnspan 24.0.0

**Upgrading from Turnspan 23?** Follow the [migration guide](migrations/23-to-24.md)
to check model settings and handoff names before switching workers.
Python 3.14 remains the minimum. SQLite stays at schema 5.

- **Breaking change.** Turnspan rejects raw
  options that can replace the agent’s tools, checked input, parent
  response or delivery settings. Move them to the
  [agent, server or typed model settings](concepts/model-memory.md#set-provider-options).
  Detached background execution is unsupported.
- [Approval recovery](guides/tool-approvals.md#recover-after-a-restart)
  keeps the selected agent tool when model defaults and registration
  order change across a restart. Ambiguous handoff names now fail
  before a pending review is saved.
- A live correction that replaces an unfinished response now retracts
  its [generated images](guides/stream-generated-images.md), including
  completed image items. Queued corrections keep completed responses.
- The Agents SDK dependency moves to
  [`2f528e5`](https://github.com/openai/openai-agents-python/commit/2f528e51155b440faded31ef9b6739e13d2396cc).
  Regenerate your lockfile with Git access to GitHub. The previous and
  new revisions both report `0.30.0`.
  Maintainers can [test an exact revision](maintainers/upstream.md#check-a-candidate-sdk)
  before changing the lockfile.
- The [model monitor](guides/let-users-pick-tools-and-models.md#follow-the-picker-issue)
  now tracks missing example models and upcoming shutdowns in one GitHub
  issue. It closes the issue after a complete, healthy check and reopens
  it if a problem returns. Conflicting shutdown dates or interrupted
  pagination leave the issue untouched. Monitoring remains advisory.

## Turnspan 23.0.0

**Before upgrading from Turnspan 22**, finish waiting and accepted local
function approvals on the original workers. Back up SQLite before opening
the database with Turnspan 23. Opening it upgrades the schema to 5 even
when live input is off. Turnspan 22 cannot reopen the upgraded database.
Follow the [migration guide](migrations/22-to-23.md) for custom stores and
how to switch workers together.

**Installation requires Python 3.14 or later and Git access to GitHub.**
The Turnspan wheel depends on [Agents SDK commit `1f447a8`](https://github.com/openai/openai-agents-python/commit/1f447a8bb80038fcd9e7db494eb5b86b84a4d34b).
The published `0.30.0` package lacks the required changes. Remove any
override that forces the index package and regenerate the app lockfile.

- [Show effective arguments](guides/tool-approvals.md#show-safe-summaries)
  with `ToolReview.effective_arguments`. Turnspan checks available defaults
  and converted values again before resuming an approved local function.
- Declare custom handoff destinations in `Handoff.target_agents`. Restoring
  an approval checks the saved owner without running the routing callback
  again. Missing or ambiguous destinations block recovery.
- [Input guardrails](guides/respond-to-user-message.md#prepare-new-messages-before-saving-them)
  on the starting agent and run configuration each receive a private copy of
  structured input. Use `isolate_input_guardrail` for a nested agent tool
  that builds structured input.
- [Correct a running agent](guides/respond-to-user-message.md#correct-a-running-agent)
  with `Server.steer` after enabling `live_input`. SQLite includes the queue.
  Custom stores can implement `LiveInputStore`. A successful write confirms
  queuing. An agent can finish before reading the correction.
- [Check model retirements](guides/let-users-pick-tools-and-models.md#monitor-model-retirements-in-github-actions)
  weekly and on relevant changes to `main`. GitHub Actions uses short-lived
  OpenAI credentials to warn about missing models and shutdowns within
  30 days. These warnings never block releases.
- [Verify reproducible wheels](maintainers/releasing.md#reproduce-the-wheel)
  with `uv_build==0.14.0`. Verification requires identical wheel bytes from
  the source distribution and a separate build directly from source.

## Turnspan 22.0.0

**Finish hosted MCP approvals before upgrading.** Turnspan now checks
the agent, server label and destination before accepting or resuming a
decision. Older hosted checkpoints cannot prove the destination.
[Upgrade from Turnspan 21](migrations/21-to-22.md) explains how to finish
waiting and accepted work. Local function approvals and SQLite schema 4
carry over.

- Use `ToolReview.mcp_server_label` in a private `ToolReview` formatter
  to distinguish the same tool on different servers. A missing, duplicate
  or changed destination blocks both approval and rejection before
  another model call. This includes automatic callbacks deferred by a
  manual review. See [hosted MCP recovery](guides/tool-approvals.md#a-hosted-mcp-destination-changed).
- Regenerate clients that consume `chatkit_openapi()`. The request schema
  now describes the parameters of all 16 ChatKit operations using the
  same models as the request parser. The browser protocol is unchanged.
- [Check model availability](guides/let-users-pick-tools-and-models.md#check-the-model-ids-before-rollout)
  with `--require-active-through YYYY-MM-DD` to catch scheduled shutdowns
  before deployment. The example distinguishes incomplete catalog pages
  from absent models without sending a prompt.
- The FastAPI extra now requires 0.170.9 to release discarded apps and
  dependency overrides. The lockfile also updates attrs to 26.2.0 and
  pycparser to 3.13. Python 3.14 remains the minimum.

## Turnspan 21.0.0

**Breaking change for FastAPI streams.** Turnspan now waits up to
30 seconds for each HTTP write, including the headers and closing body.
Waiting for a model or tool between events has no such limit.
[Upgrade from Turnspan 20](migrations/20-to-21.md) and regenerate your
app lockfile. Python stays at 3.14 or later and SQLite stays at schema 4.

- Set [`send_timeout_seconds`](guides/http-delivery.md#bound-stalled-stream-writes)
  to change the deadline. If you customize `ChatKitStreamingResponse`,
  use `stream_events` to observe events. Turnspan now inherits
  `stream_response` from Starlette.
- A stalled write raises `TimeoutError` and reports `delivery=failed`.
  Check the [saved outcome](api/turnspan/diagnostics.md#interpret-completion)
  before retrying. A completed reply can be reloaded even if the final
  write failed.
- Keep the original workflow and task values when an app buffers streamed
  reasoning summaries. Equal text in different tasks stays separate.
- [Check model IDs](guides/let-users-pick-tools-and-models.md#check-the-model-ids-before-rollout)
  against the project's paginated catalog before rollout. The optional
  checkout command also reports announced shutdown dates.
- Require [OpenAI Python 3.77.0](https://github.com/openai/openai-python/releases/tag/v3.77.0)
  for the core package and [FastAPI 0.170.8](https://github.com/fastapi/fastapi/releases/tag/0.170.8)
  for the HTTP extra. Repeated values in headers declared with a Python
  list alias now reach the route together.
- Update the MCP dependency [SSE Starlette to 5.0.1](https://github.com/sysid/sse-starlette/releases/tag/v5.0.1)
  in the lockfile. It applies the configured send timeout to the closing
  body and rejects invalid timers.

## Turnspan 20.1.0

Update the `turnspan` wheel and regenerate your application lockfile.
The Python minimum stays at 3.14 and SQLite stays at schema 4.

- The HTTP adapter now requires [FastAPI 0.170.4](https://github.com/fastapi/fastapi/releases/tag/0.170.4)
  or later in the 0.x series. FastAPI now recognizes a dependency declared
  with a `type` alias even when a route wraps it in `Annotated`.
  This lets the app supply the authenticated user ID without exposing it
  as a query parameter.
- Add [`turnspan.fastapi.chatkit_openapi()`](guides/http-delivery.md#describe-the-endpoint-in-openapi)
  to a POST route's `openapi_extra` to describe the request envelope, JSON
  replies, event streams and errors. The demo includes this at `/docs`.
  Use `HEAD /` to check the demo page without starting a conversation.
- Send `Cache-Control: no-store` with adapter responses. Streams also
  request unbuffered delivery from supporting proxies. Oversized bodies
  rejected by `read_request` before server creation now carry a request ID.
- Require HTTPX2 `2.18.4` or later in the 2.x series in the wheel. Its
  transport [releases a pool slot when closing a response is cancelled](https://github.com/pydantic/httpx2/pull/1447).
- Require [AnyIO 4.17.0](https://github.com/agronholm/anyio/releases/tag/4.17.0)
  for the FastAPI and SQLite extras. It fixes worker cancellation and local
  socket handling. A cancelled duplicate send leaves the original SQLite
  turn active under both asyncio and AnyIO cancellation.
- Refresh the lockfile to annotated-types `0.9.0`, SSE Starlette `5.0.0`
  and PyMdown Extensions `14.1`. The [SSE Starlette change](https://github.com/sysid/sse-starlette/releases/tag/v5.0.0)
  affects custom event IDs and names. Turnspan sends JSON in data fields.

## Turnspan 20.0.0

**Breaking packaging change.** [Upgrade from Turnspan 19](migrations/19-to-20.md)
in a fresh environment. Replace the old `openai-chatkit` dependency with the
verified `turnspan` wheel and regenerate the app lockfile. Keep
`from turnspan import Server` and the ChatKit web component. SQLite stays at schema 4.

- Version Turnspan independently of ChatKit Python. The upstream baseline
  remains in the [maintenance guide](maintainers/upstream.md).
- Compare the public Python API with the previous wheel and exercise
  conversations, reviews and browser callbacks written by Turnspan 19.
- Build the stable manual from verified release metadata. Publication requires
  approval after the exact commit and its wheel pass verification.

## Turnspan 19 (`1.6.6+turnspan.19`)

Turnspan 19 keeps the previous answer when a retry fails, checks which
worker can start a model or local tool call, and gives apps a way to
verify an external write after a worker stops.

**Before upgrading**, [follow the migration from Turnspan 18](migrations/18-to-19.md).
Stop old writers and back up SQLite before opening the database with
**schema 4**. Port custom stores, widget handlers that start an agent and
diagnostic decoders. Keep Python 3.14 or 3.15 and the ChatKit web component.

### Execution and recovery

- Check ownership before model and local tool calls through the
  [Agents SDK run hooks](guides/prepare-your-app-for-production.md#test-replacement-across-workers).
  Submitting an older form cannot replace a newer pending approval,
  form or browser call.
- Inspect [execution status](guides/execution.md) across restarts. Retire
  a failed worker’s attempt with `Server.interrupt_execution`. Track external
  writes with `AgentContext.run_effect` and record verified outcomes with
  `Server.resolve_effect`. A tool timeout with an uncertain write stops
  the run even if the SDK converts the timeout into a tool result.
- [Deduplicate Python sends](guides/respond-to-user-message.md#prevent-duplicate-sends-from-python)
  with `operation_key`. Reusing a key for the same command returns a receipt.
- Keep the original transcript and private model history until a
  [retry](concepts/model-memory.md#retry-a-message) succeeds. Publish both
  together on completion.
- [Return `RunAgent`](concepts/actions.md#hand-off-to-the-agent) from an
  async widget handler. Yielding it from a generator is no longer supported.
- Follow one execution through multiple requests with `execution_id` and
  `revision` in [diagnostic schema 2](api/turnspan/diagnostics.md).

### Agents SDK and run policy

- Raise the [Agents SDK](https://github.com/openai/openai-agents-python/releases/tag/v0.30.0)
  requirement to `>=0.30.0,<0.31` and [OpenAI Python](https://github.com/openai/openai-python/releases/tag/v3.76.1)
  to `>=3.76.1,<4`.
  The SDK now [filters the whole interrupted turn](https://github.com/openai/openai-agents-python/pull/6883)
  when handing off after approval or rejection.
- Keep each message on its own [admission path](guides/respond-to-user-message.md#keep-input-and-pauses-tied-to-a-turn).
  Turnspan rejects shared SDK input queues and persistent reasoning. A
  provider pause cannot complete the turn or advance model history.
- Reject reviews that lack a saved input policy binding. Remove support
  for version 1 browser callback routes. Finish legacy interactions before
  replacing workers.
- Set a [rate limit retry budget](guides/troubleshoot.md#decide-whether-to-repeat-an-action)
  per run. Completion events include model responses and input and output
  token counts observed during this request, including after a restart.

### Thread writes and request limits

- Locked and closed threads stay readable and accept feedback. They reject
  new work, retries, renames and deletion. Custom stores must check status
  inside write transactions and accept [`require_active`](guides/custom-store.md#enforce-thread-status)
  on `patch_thread`.
- Limit [FastAPI request bodies](api/turnspan/fastapi.md) to 34 MB and
  decoded audio to 25 MB. Require nonnegative upload sizes. Return at
  most 100 records per page and use the cursor to continue.
- Load trusted widget source in an immutable Jinja sandbox. Validate
  input against the [export's JSON Schema](api/turnspan/templates.md)
  when present. Precompiled templates are no longer accepted.

### Dependencies and checks

- Update FastAPI to 0.168.5, Starlette to 1.11.2, HTTPX2 and HTTPCore2
  to 2.18.2, MCP and MCP Types to 2.4.1, SSE Starlette to 4.0.2 and
  rpds-py to 2026.12.2. The templates extra now declares `jsonschema` and
  `referencing` directly.
- Build the manual with Zensical 0.1.8 and mkdocstrings-python 2.0.12.
  The manual preview follows the checkout’s migration guide.
- Check the wheel's published requirements and extras. Rehearse the
  [upgrade from Turnspan 18](maintainers/releasing.md#verify-sqlite-upgrades)
  with the published wheel and its verified SDK versions. Chromium checks
  the original conversation after a failed retry and the replacement after
  a successful retry.

## Turnspan 18 (`1.6.6+turnspan.18`)

Turnspan 18 installs the [Agents SDK](https://github.com/openai/openai-agents-python/releases/tag/v0.28.0)
from PyPI. Installing the Turnspan wheel no longer requires Git. The
ChatKit web component, Python 3.14 minimum and SQLite schema 3 stay the same.

### Upgrading from Turnspan 17

- Replace the Turnspan wheel, remove any override for Agents SDK commit
  `459fa52` and refresh the app lockfile. Follow the [migration guide](migrations/17-to-18.md)
  to check pending approvals and browser callbacks after a restart.
- Allow `openai-agents>=0.28.0,<0.29` and `openai>=3.74.0,<4` in your app.
  The updated OpenAI Python client includes
  [async stream cleanup and retry fixes](https://github.com/openai/openai-python/releases/tag/v3.73.0)
  and [Responses tool update support](https://github.com/openai/openai-python/releases/tag/v3.74.0).
- The `fastapi` extra now requires `fastapi>=0.168.3,<1` and
  `starlette>=1.11.0,<2`. Check [multipart filenames](guides/upload-files.md#direct-upload)
  if your clients specify a form charset.

### Structured tool results

With `RunConfig.call_model_input_filter`, a request can use a summary
while the original structured tool result stays in [local history](concepts/model-memory.md#control-what-the-agent-can-reuse).
A later unfiltered request can see the full result. Remove sensitive
fields before returning tool output. Upgrading cannot restore details
already removed from saved exchanges.

### Development and verification

- Reopen pending and accepted approvals and browser callbacks from the
  published Turnspan 17 wheel on Python 3.14 and 3.15. Keep the existing
  Turnspan 15 and 16 migration checks.
- Update the lockfile to jiter `0.21.0`, platformdirs `4.16.0` and
  python-multipart `0.0.37`. Run CI with uv `0.14.0`, lint with Ruff
  `0.17.8` and test the web component with Playwright `1.66.1` and
  Chromium `161.0.8219.4`.
- Use `gpt-6.2-sol` explicitly in the agent examples to match the
  [model demo](quickstart.md#generate-model-responses). Apps choose their own model.

## Turnspan 17 (`1.6.6+turnspan.17`)

Turnspan 17 checks tool approvals before review and again after a restart,
stores each browser tool exchange once and reports where a streamed run
failed. The ChatKit web component and SQLite schema stay the same.

### Upgrading from Turnspan 16

**Stop older workers before writing new approvals or browser callbacks.**
Back up the store and follow the [migration guide](migrations/16-to-17.md).
The built-in SQLite store needs no schema upgrade. In a
[custom approval store](migrations/16-to-17.md#port-a-custom-approval-store),
add the required keyword-only argument `expected_checkpoint` to `claim_approval`.
Compare it with the saved checkpoint in the transaction that records a new decision.

Use Python 3.14 or later. Install in a fresh environment with Git and
access to GitHub. Turnspan 17 pins [Agents SDK commit `459fa52`](https://github.com/openai/openai-agents-python/commit/459fa525129d34dbfebe025669888b609bea59de).
An in-place pip upgrade can retain the older PyPI build because both report
`0.27.0`. [Verify the installed commit](migrations/16-to-17.md#verify-the-turnspan-17-sdk)
before resuming work.

### Tool approvals

- Check required agent and run-level input guardrails before offering a
  review. A cancelled check fails the turn without saving an approval.
- Verify the saved policy and input results again when listing, accepting
  or continuing a review, including after a restart. Check delegated tools
  against the child agent's own configuration. A saved review distinguishes
  tools with the same name in different namespaces, even after a restart.
- Check pending local functions before showing a review, accepting an
  approval and starting the stream. If a worker lacks the original tool,
  [restore the registration](guides/tool-approvals.md#a-worker-no-longer-has-a-pending-tool)
  and resume the saved review or receipt.

### Browser tools

- Save the current exchange once per browser callback. Local replay reuses
  the thread's history. Responses continuation selects the pending tool
  outputs from that exchange. [Resume Turnspan 16 callbacks](migrations/16-to-17.md#resume-browser-tools)
  after stopping older workers.

### Model memory

- Report [`reused_tool_call_id_count`](api/turnspan/diagnostics.md#interpret-completion)
  on request completion. Use it to investigate [missing tool results](concepts/model-memory.md#keep-tool-results-distinct)
  during local replay. Turnspan keeps the original IDs and retry behavior.

### Streaming

- Report [where an agent run failed](guides/troubleshoot.md#investigate-by-operation)
  in both delivery modes. The SDK can identify a timeout in the model
  (`agent_model`) or a check (`agent_input_guardrail` or `agent_output_guardrail`).
  Rejections keep `agent_guardrail`. Unattributed failures keep `run_agent`,
  including a callback that raises a model exception before any model call.
- Let the Agents SDK finish releasing resources when a caller cancels a
  pending stream read. Repeated cancellation during cleanup could
  interrupt a computer provider's `dispose` callback.

### Dependencies and checks

- Test [approval and callback recovery from Turnspan 16](maintainers/releasing.md#verify-sqlite-upgrades)
  with the published wheel on both Python versions. Keep the Turnspan 15
  database upgrade check.
- Require OpenAI Python `3.72.0` or later in the 3.x series. Test
  [HTTP retries](guides/troubleshoot.md#decide-whether-to-repeat-an-action)
  separately from the final turn outcome in both delivery modes.
- Raise the FastAPI minimum to `0.168.2` and the OpenTelemetry API minimum
  to `1.46.2` in their respective extras. Use Uvicorn `0.58.0` for the demo
  and browser checks.
- Refresh the lockfile to urllib3 `2.8.1`, PyYAML `6.0.5`, sse-starlette
  `4.0.1`, platformdirs `4.15.1`, jiter `0.20.1` and python-multipart `0.0.36`.
- Use uv `0.13.17` in CI and release checks. Update the Pages artifact
  upload action to `5.0.1`.
- Check the Agents SDK revision in the wheel and both installed environments.
  Exercise input checks, handoffs, restored approvals, tool history and parallel
  streams in the focused SDK tests.

### Documentation

- Include GPT-6.1 Terra for visual reasoning in the [model picker example](guides/let-users-pick-tools-and-models.md#configure-the-model-picker-in-the-composer).
  The model demo still defaults to GPT-6.2 Sol.
- Redesign the manual overview and navigation. Build the manual with
  PyMdown Extensions 14.0, Zensical `0.1.7` and Zensical UI `0.0.46` for
  improved keyboard access to mobile navigation and search.

## Turnspan 16 (`1.6.6+turnspan.16`)

Turnspan 16 saves the final reply and the agent's history together. It checks
a retry before replacing later messages and adds a request reference to help
investigate failures. The ChatKit web component needs no changes.

### Upgrading from Turnspan 15

**Opening an existing Turnspan SQLite database upgrades it to schema 3.**
Older workers cannot open the upgraded file. Rehearse on a copy, stop
old workers and back up the live database before switching versions.
Custom stores that support retries or approvals need new methods.
Follow [Migrate from Turnspan 15 to 16](migrations/15-to-16.md) for the
cutover steps, moved exception imports and Python API changes.

Python 3.14 remains the minimum. Use `openai>=3.68.0,<4` and
`openai-agents>=0.27.0,<0.28`. Apps using the `fastapi` extra also need
`fastapi>=0.168.0,<1`.

### Conversation history and retries

- Save the final reply with its model exchange before sending the final
  assistant completion event, even when tool progress updates are queued.
- Use the order the store accepts messages for both pagination and retries.
  A slow input check can let another message finish first.
- Convert a retry's input before removing later messages. Reject a stale
  retry if the selected message, attachment binding or current turn changes
  during conversion.

### Model input

- Return `ResponseUserInputContentParam` from attachment and tag converters.
  This accepts [native audio inputs](guides/upload-files.md#send-a-recording-to-the-model)
  alongside text, images and files. ChatKit dictation still returns editable text.
- Set `TURNSPAN_DEMO_MODEL=gpt-6.3-astra` to try GPT-6.3 Astra in the
  [model demo](quickstart.md#generate-model-responses). GPT-6.2 Sol remains
  the default.

### Error handling and diagnostics

- Import storage exceptions from `turnspan.errors`. Catch `TurnspanError`
  for domain failures. Use `.public()` for explicit HTTP 422 messages.
- The FastAPI adapter sets `X-Request-ID` on its responses and returns a
  redacted HTTP 500 for unexpected failures before streaming. Use
  `Server(on_diagnostic=...)` or the structured log fields to
  [investigate a failed turn](guides/troubleshoot.md).
- Separate the outer operation from the failing step in
  [versioned diagnostics](api/turnspan/diagnostics.md). Update log queries
  for [renamed fields](migrations/15-to-16.md#migrate-log-queries). Use
  `on_request_finished` to distinguish what was saved from what was sent.
- Link cleanup failures to the original failure and include the request
  reference in plain logs. Use the [JSON formatter or optional OpenTelemetry
  adapter](api/turnspan/observability.md) for structured reporting.
- Check the stored state after an ambiguous admission, retry, callback,
  approval or model reply write. Keep retry disabled when the result is
  uncertain. A failed logger or observer leaves the original outcome intact.
- Keep store failures private even when a store raises `CustomStreamError`
  or `StreamError`. Check the saved message before resubmitting a request
  that failed during admission.
- Remove `DEFAULT_ALLOW_RETRY`. `StreamError` now defaults to
  `allow_retry=False`. Omit the argument if you previously passed `None`.
  Enable retry only when the operation is safe to repeat.

### Reviews and custom stores

- Reject incompatible reviewed-text settings before running tools. Check
  the saved delivery policy again when continuing an approval.
- Use `Server.pending_reviews` to show an authorized reviewer a
  [summary of each pending call](guides/tool-approvals.md#show-safe-summaries),
  including after a restart. Your app controls the wording.
- Strengthen the [custom store checks](guides/custom-store.md#check-your-apps-store)
  for message persistence, turn ownership, form replay and retries. SQLite
  now rejects `:memory:` and empty paths at construction.

### Dependencies and release checks

- Test SQLite upgrades from the published Turnspan 15 wheel in CI and
  release verification. Retry a message with private tool history and
  resume pending and accepted approvals after a restart.
- Exercise overlapping turns, retry races and store contracts against the
  installed wheel on Python 3.14 and 3.15. Simulate lost acknowledgments,
  SDK timeouts, tracing failures and interrupted delivery. Check in Chromium that the
  visible failure reference matches the HTTP header and application report.
- Update the repository lockfile to OpenAI Python `3.68.0`, FastAPI
  `0.168.0` and idna `3.22`. The Agents SDK stays at `0.27.0`.
- Update MCP's `sse-starlette` dependency to `3.8.0` in the lockfile.
  It now closes the response iterator when a client disconnects.
- Raise the demo minimums to HTTPX2 `2.18.1` and Uvicorn `0.56.0`, and
  the documentation minimum to Zensical `0.1.6`.
- Test the minimum versions of the core dependencies and all extras
  together on Python 3.14 and 3.15.
- Run browser checks with Playwright `1.66.0` and Chromium `160.0.8195.19`.
  Run `make browser-install` to refresh the local browser.
- Update Ruff to `0.17.7` and pin uv `0.13.15` in CI and release workflows.
  Run the optional free-threaded tests on both Python 3.14 and 3.15.

## Turnspan 15 (`1.6.6+turnspan.15`)

Turnspan 15 connects an Agents SDK agent to the ChatKit web component. The
Python API moves to `turnspan`, and the wheel includes both OpenAI SDKs.
Turnspan stores completed model exchanges separately from the visible
transcript, so a follow-up can reuse earlier tool results. A retry restores
the model context that preceded the selected message.

### Upgrading from Turnspan 14

Port the Python imports, server constructor, and any custom actions. Rehearse
the SQLite schema upgrade on a copy before switching writers. The old
transcript stays visible. The first new turn starts fresh model history.
Apps on Turnspan 13 can move directly to 15 after applying both sets of API changes.
[Migrate from Turnspan 14 to 15](migrations/14-to-15.md)

### Model memory and widget actions

- The server replays prior model exchanges locally by default. Apps using
  eligible OpenAI Responses models can opt into provider response IDs.
  Custom stores persist the final reply and private exchange together.
  [Model memory](concepts/model-memory.md)
- Apps with tool approvals should check the SDK's limits on restoring
  filtered handoffs and nested agent tools. [Approval migration checks](migrations/14-to-15.md#check-tools-that-pause-for-approval)
- Widget action handlers return typed results for edits, previews, forms,
  and agent runs. Saved widget edits check the revision to prevent an older
  request from overwriting a newer edit.
  [Widget actions](guides/build-interactive-responses-with-widgets.md)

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
- Turnspan checks the caller's access to the thread and every feedback target
  before running the app's feedback handler. An unavailable target prevents
  the whole submission. [Feedback guide](guides/handle-feedback.md)

## Turnspan 14 (`1.6.6+turnspan.14`)

Pre-save user message checks and checkpoint-scoped approval IDs.

### Upgrading from Turnspan 13

[Published migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/v1.6.6%2Bturnspan.14/docs/release.md#upgrading-from-turnspan-13)

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.6%2Bturnspan.14)

## Turnspan 13 (`1.6.6+turnspan.13`)

Packaged SQLite storage and durable upload, callback, and approval continuations.

### Upgrading from Turnspan 12

[Published migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/v1.6.6%2Bturnspan.13/docs/release.md#upgrading-from-turnspan-12)

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.6%2Bturnspan.13)

## Turnspan 12 (`1.6.6+turnspan.12`)

Attachment setup, browser callbacks, widget actions, and HTTP streaming.

### Upgrading from Turnspan 11

[Published migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/v1.6.6%2Bturnspan.12/docs/release.md#upgrading-from-turnspan-11)

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.6%2Bturnspan.12)

## Turnspan 11 (`1.6.6+turnspan.11`)

Attachment deletion authorization and Agents SDK 0.26.2.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.6%2Bturnspan.11)

## Turnspan 10 (`1.6.5+turnspan.10`)

Typed approval checkpoints and Agents SDK 0.26.1.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.10)

## Turnspan 9 (`1.6.5+turnspan.9`)

OpenAI Python 3.60 and a dependency refresh.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.9)

## Turnspan 8 (`1.6.5+turnspan.8`)

Agents SDK 0.26 and expanded store contract checks.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.8)

## Turnspan 7 (`1.6.5+turnspan.7`)

Store pagination, form handling, and reviewed replies.

### Upgrading an app from Turnspan 6

[Published migration guide](https://github.com/michaelgiraldo/chatkit-python/blob/v1.6.5%2Bturnspan.7/docs/release.md#upgrading-an-app-from-turnspan-6)

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.7)

## Turnspan 6 (`1.6.5+turnspan.6`)

Durable turn ownership and linked browser tool continuations.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.6)

## Turnspan 5 (`1.6.5+turnspan.5`)

Development milestone. Saved display workflow resumption.

## Turnspan 4 (`1.6.5+turnspan.4`)

Development milestone. Workflow history controls.

## Turnspan 3 (`1.6.5+turnspan.3`)

Typed turns, optional integrations, FastAPI, and a runnable demo.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.3)

## Turnspan 2 (`1.6.5+turnspan.2`)

Nested ListView widgets and stable Chat Completions item IDs.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.2)

## Turnspan 1 (`1.6.5+turnspan.1`)

Python 3.14 baseline and stream cleanup improvements.

[Release notes](https://github.com/michaelgiraldo/chatkit-python/releases/tag/v1.6.5%2Bturnspan.1)
