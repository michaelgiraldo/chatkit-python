# Respond to a user message

## Build and run your ChatKit server

Create a native Agents SDK agent and a Turnspan server. The same server handles
ordinary messages, retries, browser tool outputs and resumed tool approvals.
The official ChatKit browser posts to your FastAPI endpoint.

```python
from dataclasses import dataclass
from agents import Agent
from turnspan import Server
from turnspan.agents import AgentContext
from turnspan.sqlite import SQLiteThreadStore


@dataclass(frozen=True)
class RequestContext:
    user_id: str


agent = Agent[AgentContext[RequestContext]](
    name="Assistant", instructions="Answer the user's question clearly."
)
store = SQLiteThreadStore[RequestContext]("threads.db")
server = Server(agent, store=store)
```

Your endpoint authenticates the caller and supplies a fresh request context.
An agent tool can read it from `ctx.context.request_context`. Register server
tools, handoffs, instructions and guardrails directly on the SDK agent.

### Prepare new messages before saving them

Pass an async `prepare_user_message(thread, proposed_message, context)` callback
to enrich or reject incoming messages. Return a message with its original
identity, timestamp and verified attachment IDs. Raise `InvalidOperationError`
to reject it before persistence, attachment binding, supersession or inference.
Retries and continuations use the stored input.

Agents SDK input guardrails execute inside the run, after Turnspan accepts the
user's message. A parallel guardrail can overlap model execution. A blocking
guardrail can prevent the first model call, but the submitted message is already
in the browser thread. Use the preparation callback when admission itself must
depend on your check. A failed run does not advance completed model history.
These input and output guardrails come with the Agents SDK. Turnspan requires
neither the separate `openai-guardrails` package nor Presidio. If your app
uses a separate PII detector, call it in `prepare_user_message` when a match
should prevent storage of the original input.

### Observe the turn outcome

Pass an async `on_turn_finished(turn, outcome)` callback to record the outcome
of a turn that started running. A visitor can disconnect after seeing only
part of an answer. A paused approval yields `WAITING`. An ordinary browser
cancellation yields `CANCELLED`. Use `turn.id` to correlate the callback with
the request.

If a storage failure prevents the turn from settling, Turnspan cannot confirm
the outcome and skips the callback. Monitor the `finish_turn` diagnostic for
this case. A failure inside the callback is logged as `on_turn_finished` after
settlement. [Production diagnostics](prepare-your-app-for-production.md#monitor-your-chatkit-endpoint)

### Pause for tool approval

Use an `ApprovalThreadStore` for Agents SDK tools that require human review.
The [SQLite store](../api/turnspan/sqlite.md) implements this
capability across database connections. When the SDK interrupts for approval,
Turnspan captures the paused run, saves its private checkpoint and marks
the original turn `WAITING` in one store transaction. The store scopes both
by the authenticated owner, thread, and turn. A failed save produces a
generic stream error and a `FAILED` turn.

Authenticate and authorize the reviewer in your application endpoint. Use
`store.load_pending_approval(thread_id, turn_id, context)` to read the
pending Turnspan review IDs for that checkpoint. Keep the checkpoint payload
and native provider state in private storage. Send exactly one boolean
decision per review ID. The IDs let Turnspan distinguish separate approvals
that reuse a provider call ID. Use
`server.approve(thread_id, turn_id, decisions, context)` to save the decision
and receive an `ApprovalReceipt` with the successor ID and its recorded state.
Open a stream while the successor is `ACCEPTED`. An identical submission
returns the same successor and its current state. Conflicting decisions raise
`ConflictError`. Apply your app's usual error mapping for conflicting decisions
and missing resources.

```python
from fastapi import Response
from fastapi.responses import JSONResponse

from turnspan.fastapi import ChatKitStreamingResponse
from turnspan.store import ConflictError
from turnspan.turns import TurnState


async def submit_review(
    thread_id: str,
    approval_turn_id: str,
    decisions: dict[str, bool],
    context: MyRequestContext,
) -> Response:
    receipt = await server.approve(thread_id, approval_turn_id, decisions, context)
    state = receipt.state
    if state is TurnState.ACCEPTED:
        try:
            stream = await server.continue_approval(thread_id, receipt.turn_id, context)
        except ConflictError:
            state = await store.load_turn_state(thread_id, receipt.turn_id, context)
        else:
            return ChatKitStreamingResponse(stream)
    return JSONResponse({"turn_id": receipt.turn_id, "state": state.value})
```

If two streams open while the same successor is accepted, only the stream
that starts the turn in the store resumes the agent. The other stream ends
without events. Your app can read the recorded state by successor ID.
`resume_approval` combines the two calls to stream immediately. Map a
continuation conflict through your app's usual error handling when using
that shortcut.

The server restores native SDK run state and the original delivery mode. Reopen
with the same tool definitions, model policy and authorized store after a
restart. Keep checkpoints private. Before upgrading workers, finish or expire
pending runs that use an incompatible format. [Agents SDK versioning](https://openai.github.io/openai-agents-python/human_in_the_loop/#versioning-pending-tasks)

### Wire ChatKit to your web framework

Expose a single `/chatkit` endpoint. Install the `fastapi` extra to use the
adapter with your `Server` instance. Construct the request context
in your app and pass it into the adapter. Supply an authentication dependency that returns the verified user ID. Use
the packaged SQLite store for a local or single-host server, or supply your
own store.

```python
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response

from turnspan import Server
from turnspan.fastapi import process_request

app = FastAPI()
store = MyPostgresStore(conn_info)
server = Server(agent, store=store)


@app.post("/chatkit")
async def chatkit_endpoint(
    request: Request,
    user_id: Annotated[str, Depends(get_current_user_id)],
) -> Response:
    context = MyRequestContext(user_id=user_id)
    return await process_request(server, request, context)
```

The adapter serves JSON or an SSE stream. It returns HTTP 400 for malformed
JSON, HTTP 422 for an invalid or unsupported operation, HTTP 404 for a
missing resource, and HTTP 409 for a conflict with the current thread state.
Once streaming begins, execution failures can reach the client as SSE error events.
[FastAPI adapter reference](../api/turnspan/fastapi.md)

For custom HTTP delivery, pass the parsed ChatKit request to `server.process(parsed_request, context)`
and handle the result in your endpoint. For an accepted turn,
`StreamingResult.thread_id` and `StreamingResult.turn_id` are available before
the first event. You can return a `ChatKitStreamingResponse` subclass for custom
event handling with Turnspan's SSE encoding and disconnect cleanup.
[Custom HTTP delivery](prepare-your-app-for-production.md#own-custom-http-delivery)

### How request context flows into ChatKit

`Server[TContext]` and the storage interfaces use a request context type
you choose. Construct it per request and pass it to `server.process`. Read it
from `turn.context` in the turn hooks and from the `context` argument in your
store methods.

```python
from turnspan.protocol import parse_request

context = MyRequestContext(user_id=authenticated_user_id)
result = await server.process(parse_request(await request.body()), context)
```

Build authorization fields in the context from your authenticated application
session. Treat metadata in the request body as client input.
With FastAPI, pass the server, the HTTP request, and your context to
`turnspan.fastapi.process_request`. For custom transports, use `parse_request`
on inbound JSON and `encode_message` or `encode_sse` for outbound JSON or
SSE. The encoders wrap pending browser tool arguments as `{item_id, input}`.
Application events, models, and storage keep the browser arguments and
output unwrapped. A custom encoder must preserve the wire format in both streamed
events and saved items loaded by the browser. The inbound operation supplies
the browser's `{item_id, output}` inside `params.result`.
`ClientToolCallItem` and `ThreadStreamEvent` contain browser data only.
`ClientToolRequest` and `ClientToolInvocation` are server-side types.
[Protocol helpers](../api/turnspan/protocol.md) ·
[Browser callback contract](update-client-during-response.md#register-the-client-tool-in-chatkitjs)

## Implement your ChatKit data store

Implement `ThreadStore` to persist threads, turn state, and transcript items.
The packaged [SQLite store](../api/turnspan/sqlite.md) implements the full
contract. A custom store can implement `claim_pending_item` for forms,
`claim_client_tool` for browser callbacks, `truncate_after` for retries, and
`delete_thread` for caller-initiated thread deletion. The base methods reject unsupported operations.
Use `load_model_history` to read the authorized predecessor of a running turn.
When Turnspan calls `stage_model_exchange`, keep the exchange private to that
turn until successful completion. Discard staged data on failure, cancellation
or supersession. The final assistant reply has a separate atomic write,
`commit_model_reply`, described below.
[Model memory](../concepts/model-memory.md)

Keep supported operations atomic. Use `patch_thread` to edit saved fields and yield the result of
`Server.update_thread` when a connected client should see an edit.
For `load_thread_items(..., include_hidden=False)`, filter private items before computing the page and its cursor. Turnspan rejects a browser page that contains either hidden item type. Keep the underlying native exchanges outside the transcript.

Keep one current turn ID per authenticated thread. `begin_turn` saves the
trigger, supersedes the current turn, and cancels any pending callback in
one transaction. Include the keyword-only parameter `verified_attachments`
with a default of `()` in a custom store. The server passes an empty tuple
for text-only messages. A retry and a successful pending-item claim establish
their new owner in the same transaction as the history change. Validate
current ownership inside each turn-scoped write transaction. A read before
the write is insufficient because another request can take ownership
between the two operations. Keep network and model calls outside these
transactions. Submit agent tools or widget actions through `Server` for fenced
SDK writes, and pass `turn.id` to any app-managed store writes that belong
to that response. A new turn on the same server instance can stop an older
run while it waits for a model event. While forwarding transient
updates, the server checks ownership at most once per 250 ms of emitted
updates, with fresh checks at durable event boundaries. A transient frame
already in flight can still reach the browser when a newer turn takes ownership.

Implement `commit_model_reply` as one write transaction. Check the running
owner, insert the final assistant item, and commit the native model exchange.
With `finish_turn=True`, settle the turn in that same transaction. A widget
action that embeds an agent can continue emitting application results after
the model reply commits.

Use [`finish_turn_state`](../api/turnspan/turns.md#turnspan.turns.finish_turn_state)
to calculate a terminal transition after reading the saved state and current
ownership inside the store transaction. The helper leaves superseded turns
alone. Closing an ordinary accepted stream before it starts marks it
abandoned. A saved approval successor can be opened again while accepted.

If a visitor submits an older form from a second tab while a newer reply is
starting or running, the FastAPI adapter returns HTTP 409. The newer reply
continues and the form stays pending. To implement this behavior, save the
issuing turn ID with the form. Compare it with the active turn inside the
transaction that claims the form. A form issued by the active turn can be
answered immediately. Once the newer reply finishes, an older pending form
can be submitted again. Save the original submission and successor ID in the same transaction. An identical callback returns the same successor. A different submission for that form raises a conflict.

For a retry, `truncate_after` returns the retained `UserMessageItem`. Restore the model predecessor recorded for that message at admission. Before
returning, atomically make later items disappear from pagination and direct
`load_item` reads using the same stable order as `load_thread_items`. For
stores with a bounded transaction size, commit the visibility change in one
operation and reclaim inactive records separately under your retention
policy. Test retrying a history larger than a single write batch.

To support uploads, pass an `AttachmentService` backed by an
`AttachmentFileStore`. Implement `AttachmentRecordStore` on your conversation
store and bind verified files in the transaction that accepts the message.
Supply the service's `prepare_upload` callback for two-phase uploads.
[Attachment setup](accept-rich-user-input.md#configure-an-upload-strategy)

### Implement the client tool lifecycle

Extend `ClientToolThreadStore` from `turnspan.store` to enable browser tool
callbacks. It requires the registration, claim, lookup, status, and cancellation
methods below in addition to the `ThreadStore` contract. Apps that serve text
or structured input can use `ThreadStore` directly.

Keep the browser's `ClientToolCallItem` in the transcript and the
`ClientToolInvocation` in private storage, keyed by the same authenticated
owner, thread, and item ID. The private record holds the original turn ID,
provider call ID, and any native model data. Apply your application's
model-history access and retention rules to that record.

- In `register_client_tool_call`, verify the originating turn is current
  and running, then insert both records and the pending status in one
  transaction. Reject another pending call in the same thread, reuse of
  a callback ID, and attempts to write a tool item through ordinary
  transcript methods.
- In `claim_client_tool`, load the exact scoped item by ID and verify the
  pending status and originating turn ownership. In the same transaction
  save the completed item and lifecycle status, accept the successor, and link it
  as `continuation_turn_id`. Return the thread, completed item, and private
  invocation to the server. A repeat with the same JSON output returns
  that invocation and its saved successor ID. Reject a changed output.
  Leave an accepted successor recoverable if the request closes before start.
- Expose `load_client_tool_status` and `load_client_tool_invocation` only
  through the authorized store. From the invocation, use its
  `continuation_turn_id` with `load_turn_state` to tell whether the
  accepted callback's agent ran.
- In `truncate_after`, cancel the pending call as part of the retry.
  In `delete_thread_item`, cancel the pending call if its item is deleted.
  Keep lifecycle records after retry or item deletion so
  `load_client_tool_status` can still report their state. In
  `delete_thread`, remove those records with the rest of the thread.
- In browser-visible pagination (`include_hidden=False`), exclude pending
  tool items with cancelled or unregistered callbacks before calculating
  the page and cursor.
- Make `cancel_client_tool_call` safe to repeat. It cancels only the
  specified pending ID. If the call is already completed or cancelled, or a
  different ID is pending, keep that state unchanged. ChatKit uses this
  during cleanup when a stream fails to finish its browser-tool handoff.
  Finishing a current turn without a handoff also closes its pending
  callback.

The packaged [SQLite store](../api/turnspan/sqlite.md) scopes history and
callbacks by authenticated owner.
Test concurrent claims and verify that cancellation and completion remain
effective after reopening durable storage. Treat the returned tool output
as client input before using it in any application decision.

### Use the packaged SQLite store

[`SQLiteThreadStore`](../api/turnspan/sqlite.md) scopes records by
`context.user_id`. Supply that ID from your authenticated application session.
Use a database file dedicated to Turnspan, which checks its schema version and
migrates the original example schema when it opens the file.

```python
from dataclasses import dataclass

from turnspan.sqlite import SQLiteThreadStore


@dataclass(frozen=True)
class RequestContext:
    user_id: str


store = SQLiteThreadStore[RequestContext]("chat.sqlite3")
```

Install the `sqlite` extra and pass `store` to your `Server`. Each
async store method runs its SQLite
operation on a worker thread that opens and closes its own connection.
Waiting on a database lock leaves the event loop available, and an in-flight
database operation can finish during request cancellation. Configure [attachment storage](accept-rich-user-input.md#configure-an-upload-strategy)
if your app supports uploads.

### Keep old and new timestamps sortable

Turnspan writes timestamps with a UTC offset. Existing records may contain
timestamps without an offset. Find the timezone used by the old writer and
use it to interpret those records. For example, if the old writer ran in
UTC, pass `UTC` as `legacy_timezone`.

```python
from datetime import UTC, datetime, tzinfo


def normalize_created_at(value: datetime, legacy_timezone: tzinfo) -> datetime:
    if value.utcoffset() is None:
        value = value.replace(tzinfo=legacy_timezone)
    return value.astimezone(UTC)
```

Use the same `(normalized_created_at, id)` ordering for history pages,
cursor lookups, and retry truncation. If your database stores a separate
sort key, apply the same normalization to its old and new keys. Check
pages and retries that cross the boundary between legacy and newer items.

### Check your app's store

Run `check_thread_store` for every thread store, including text-only apps. It
checks user isolation, turn ownership, native model history, and concurrent patches. It follows
history cursors in both directions through
interleaved visible items and app and SDK context notes. Each visible item
must appear exactly once, and a browser cursor must never expose a private
item ID. Set `check_structured_input=False`, `check_retry=False`, or
`check_thread_deletion=False` for features your app leaves disabled.

For browser tools, also run `check_client_tool_store` to verify private
invocations, exact callback claims, cancellation, and visible history. It
accepts the same flags for retry and thread deletion.

For widget edits, run `check_widget_store` on two connections to exercise revision checks and competing writes.

For human tool approvals, run `check_approval_store` against the two store
connections. It verifies owner isolation, replay of identical decisions, and
that two workers cannot start the same approved continuation.

Run these checks against a disposable database. Each creates a synthetic thread.
When `check_thread_deletion=False`, dispose of the database to remove it.

If your request context holds mutable state, pass a `context_factory` to the
thread, browser tool, and approval checks. It receives the visitor's template and returns a new context with the
same user and tenant identity. Two submissions from one visitor then have
separate request state. Operations within a single simulated turn share their
context. Omitting the factory reuses the supplied contexts.

```python
import pytest

from turnspan.store_checks import (
    check_approval_store,
    check_client_tool_store,
    check_thread_store,
    check_widget_store,
)


def new_request(template: RequestContext) -> RequestContext:
    return RequestContext(user_id=template.user_id)


@pytest.mark.asyncio
async def test_app_store(tmp_path):
    path = tmp_path / "contract.sqlite3"
    store = SQLiteThreadStore[RequestContext](path)
    peer = SQLiteThreadStore[RequestContext](path)
    user = RequestContext(user_id="example-user")
    other = RequestContext(user_id="other-example-user")
    await check_thread_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
    await check_approval_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
    # Include these checks for stores that support widget edits or browser tools.
    await check_widget_store(store, user, other_context=other, peer=peer)
    await check_client_tool_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
```

Supply independent store instances sharing the test database so the two
calls can contend across connections. The SQLite example runs those
transactions in separate workers. An adapter that calls a synchronous
driver directly on the event loop runs the calls in sequence.

Customize ID generation by overriding `generate_thread_id` and `generate_item_id` if you need external or deterministic IDs. The server stores native model history separately from thread metadata.

## Generate a response using your model

Turnspan passes the current input and its authorized private history to the
Agents SDK. Each successful exchange preserves replayable native items,
including private function calls and results. Opening an old thread reads the
browser transcript. Retrying an earlier question selects its original parent.
See [Model memory](../concepts/model-memory.md) for retention, context limits,
and provider-managed response IDs.

### Deliver reviewed text

Add an output guardrail to the agent and pass `delivery="reviewed_text"` to
`Server`. The browser receives final text after review. A failed check retains
no candidate in completed model memory. Use streaming delivery for live
citations, images, or tools that return a value from the browser. Human
approval of a server tool works with both policies.

In streaming delivery, the browser can show an item before an agent or
function-tool guardrail rejects the run. Turnspan asks the store to delete the
items from that run before sending removal events. SQLite deletes the batch
in one transaction. Implement `ThreadStore.delete_thread_items` in one
transaction if your custom store needs the same guarantee. Its default
implementation calls `delete_thread_item` for each ID. Apply the same owner
and turn checks to the batch, and tolerate IDs already absent because an item
can reach the browser before it is saved. A storage outage can
leave previously visible items in the transcript. Reviewed-text delivery
keeps candidate text out of the browser until the review passes.

### Customize input and output

Pass `input_converter=lambda context: MyInputConverter(context)` for entities
or files requiring authorized lookup. Use `stream_converter=MyOutputConverter()`
for citation or image presentation. Use tools and request-scoped instructions
for application context. Let the runtime retain the native history of each
completed turn.

See the [browser tool guide](update-client-during-response.md),
[attachment guide](accept-rich-user-input.md), and [runnable agent
example](../examples/model_quickstart.py).
