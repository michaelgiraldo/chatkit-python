# Respond to a user message

This guide covers how to implement and run a ChatKit server that responds to user messages, including thread loading, inference, event streaming, and persistence.

## Install ChatKit

Follow the [quickstart installation instructions](../quickstart.md#run-your-chatkit-server)
to install the fork and FastAPI for this example.

## Build and run your ChatKit server

The adapter and your ChatKit server work together:

1. Accept HTTP requests from your client.
2. Build a request context in your app, including the authenticated user ID.
3. Dispatch the request and call your `respond` hook for turns that generate a reply.

Pass `responder=respond` to `ChatKitServer` to use an async generator
function. Override `respond(self, turn)` in a subclass when your app needs
other server hooks. Register streaming widget actions separately with
`stream_actions={action_name: handler}`.

### Define a request context

First, define a small context object that will be created per request and passed through your server, store, and agents:

```python
from dataclasses import dataclass


@dataclass
class MyRequestContext:
    user_id: str
```

### Set up your responder and input policy

Pass an async generator as the server's responder. The turn includes
`turn.id`, `turn.thread`, `turn.context`, and a typed trigger in `turn.input`.
Yield `TextReply` with a string or async iterable of text. Use `ShowWidget`
for a widget. The runtime assigns IDs, writes the resulting items, and
streams the corresponding events. For advanced integrations, the responder
can also yield typed ChatKit events.

```python
from collections.abc import AsyncIterator

from chatkit.errors import InvalidOperationError
from chatkit.models import (
    ThreadMetadata,
    UserMessageItem,
)
from chatkit.server import ChatKitServer
from chatkit.turns import ResponderEvent, TextReply, Turn


async def prepare_user_message(
    thread: ThreadMetadata, item: UserMessageItem, context: MyRequestContext
) -> UserMessageItem:
    if len(item.attachments) > 3:
        raise InvalidOperationError("Attach at most three files per message.")
    return item


async def respond(turn: Turn[MyRequestContext]) -> AsyncIterator[ResponderEvent]:
    # Replace this with your inference pipeline.
    yield TextReply(f"Thanks for your message, {turn.context.user_id}.")


server = ChatKitServer(
    store,
    responder=respond,
    prepare_user_message=prepare_user_message,
)
```

`Turn.input` identifies what started or continued the response.

| Input | Payload |
| --- | --- |
| `UserMessageTurn` | The saved user `.message` on a new or existing thread. |
| `ClientToolTurn` | The saved display item in `.tool_call` and its private `.invocation`. |
| `StructuredInputTurn` | The answered or skipped structured input `.item`. |
| `ApprovalTurn` | The reviewed run's `.parent_turn_id`, private `.checkpoint`, and `.decisions`. |
| `RetryTurn` | The existing user `.message` that starts the retry. |
| `WidgetActionTurn` | The incoming `.action` and optional widget `.sender`. Register its handler by name with `stream_actions`. |

### Prepare new messages before saving them

Pass an optional `prepare_user_message` callback to check or enrich new user
messages. Turnspan calls it for thread creation and message append after
resolving attachments. It runs before Turnspan saves the message, binds
attachments, takes ownership of the thread, or calls the responder. The
thread snapshot already has an ID, including for a new thread. Return a
`UserMessageItem` with its original identity and verified attachment IDs.
Retries and continuations use their stored inputs.

Raise `InvalidOperationError` with a client-safe message to return HTTP 422
from the FastAPI adapter before opening an event stream. Raise
`CustomStreamError` with a user-facing message to send an SSE error event.
In either case, ChatKit performs no writes for the rejected message and
reports no turn outcome.

Use this callback for input that should stay out of conversation history if
your app rejects it. An Agents SDK input guardrail runs after Turnspan
accepts the message. Even a blocking SDK guardrail can leave that saved
message in history for a later turn.

### Observe the turn outcome

Use `on_turn_finished(turn, outcome)` for app work that depends on the
result. Once a turn starts, ChatKit calls the hook after server persistence
or cancellation cleanup.

| Outcome | Meaning |
| --- | --- |
| `COMPLETED` | The response finished successfully. |
| `WAITING` | The response left a pending browser tool, a form, or a saved approval checkpoint. |
| `CANCELLED` | The response was interrupted. |
| `FAILED` | An error stopped the response or was sent in the stream. |
| `SUPERSEDED` | A newer request took ownership of the thread before this response finished. |

Stage app data in the request context and commit it on the outcome your app
expects. See the examples for [response IDs](#using-previous_response_id-openai-responses-api-only)
and [structured results](#save-structured-tool-results-after-a-turn).
[Turn types](../api/chatkit/turns.md)

Use `store.load_turn_state(thread_id, turn_id, context)` to inspect the
persisted milestones. If you own a `StreamingResult`, read
`result.final_state` after consuming or closing it to get the state from
finalization without another store read. It is `None` for a stream without a recorded final state, such as a duplicate stream
that loses the right to start or a stream whose turn was deleted. A saved trigger or callback first
records `ACCEPTED`.
The server records `RUNNING` when it starts processing the stream. Closing a stream before that transition normally records `ABANDONED`. An
accepted approval successor stays `ACCEPTED` so the app can open it again.
The hook runs for started turns. The browser can disconnect after a message or callback is
saved, so delivery to the browser has its own evidence. Use a fresh user
turn to recover an abandoned callback. A crash can leave the last saved
milestone in storage. Your app owns any recovery of external side effects.

Attach request-scoped resources to the response lifetime and release them
when it closes. ChatKit logs exceptions from `on_turn_finished`.

### Pause for tool approval

Use an `ApprovalThreadStore` for Agents SDK tools that require human review.
The [SQLite store](../api/chatkit/sqlite.md) implements this
capability across database connections. Turnspan closes the responder when
it receives `ApprovalRequired`, then saves the private checkpoint and marks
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

from chatkit.fastapi import ChatKitStreamingResponse
from chatkit.store import ConflictError
from chatkit.turns import TurnState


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
that starts the turn in the store runs the responder. The other stream ends
without events. Your app can read the recorded state by successor ID.
`resume_approval` combines the two calls to stream immediately. Map a
continuation conflict through your app's usual error handling when using
that shortcut.

The packaged `AgentResponder` forwards `ApprovalRequired` and resumes
`ApprovalTurn` for you. In a custom responder, forward `ApprovalRequired`
from `stream_agent_response` and handle `ApprovalTurn` as shown below.
Rebuild the `AgentContext` for the successor and use the same agent and tools
associated with the paused run. Keep any additional data those tools need in
your application's scoped storage.

```python
from contextlib import aclosing

from chatkit.agents import resume_agent_response
from chatkit.turns import ApprovalTurn

if isinstance(turn.input, ApprovalTurn):
    async with aclosing(
        resume_agent_response(
            agent_context, agent, turn.input.checkpoint, turn.input.decisions
        )
    ) as events:
        async for event in events:
            yield event
    return
```

The resumed run inherits the checkpoint's delivery mode. A run paused in
`reviewed_text` mode still waits for the final text to pass its output
guardrail before displaying it. Supply the original `run_config`, `session`,
or `converter` if the run uses one. Another pause records a checkpoint under
the successor turn. Consume or close the returned stream through the usual
response lifecycle. If the response closes before execution starts, the same
successor stays available after a restart. If execution has already started,
inspect its recorded state before deciding how to recover any external work.

Resolve reviews from the previous approval format before deploying Turnspan
14, or expire them through your app's own review lifecycle. Resume
checkpoints with the same or a newer compatible Agents SDK.
[OpenAI's guidance on versioning pending approvals](https://openai.github.io/openai-agents-python/human_in_the_loop/#versioning-pending-tasks)

### Wire ChatKit to your web framework

Expose a single `/chatkit` endpoint. Install the `fastapi` extra to use the
adapter with your `MyChatKitServer` instance. Construct the request context
in your app and pass it into the adapter. Supply an authentication dependency that returns the verified user ID. Use
the packaged SQLite store for a local or single-host server, or supply your
own store.

```python
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response

from chatkit.fastapi import process_request

app = FastAPI()
store = MyPostgresStore(conn_info)
server = MyChatKitServer(store)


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
During a stream, ChatKit can report responder errors as SSE error events.
[FastAPI adapter reference](../api/chatkit/fastapi.md)

For custom HTTP delivery, call `server.process(operation, context)` directly
and handle the result in your endpoint. For an accepted turn,
`StreamingResult.thread_id` and `StreamingResult.turn_id` are available before
the first event. You can return a `ChatKitStreamingResponse` subclass for custom
event handling with Turnspan's SSE encoding and disconnect cleanup.
[Custom HTTP delivery](prepare-your-app-for-production.md#own-custom-http-delivery)

### How request context flows into ChatKit

`ChatKitServer[TContext]` and the storage interfaces use a request context type
you choose. Construct it per request and pass it to `server.process`. Read it
from `turn.context` in the turn hooks and from the `context` argument in your
store methods.

```python
from chatkit.protocol import parse_request

context = MyRequestContext(user_id=authenticated_user_id)
result = await server.process(parse_request(await request.body()), context)
```

Build authorization fields in the context from your authenticated application
session. Treat metadata in the request body as client input.
With FastAPI, pass the server, the HTTP request, and your context to
`chatkit.fastapi.process_request`. For custom transports, use `parse_request`
on inbound JSON and `encode_message` or `encode_sse` for outbound JSON or
SSE. The encoders wrap pending browser tool arguments as `{item_id, input}`.
Application events, models, and storage keep the browser arguments and
output unwrapped. A custom encoder must preserve the wire format in both streamed
events and saved items loaded by the browser. The inbound operation supplies
the browser's `{item_id, output}` inside `params.result`.
`ClientToolCallItem` and `ThreadStreamEvent` contain browser data only.
`ClientToolRequest` and `ClientToolInvocation` are server-side types.
[Protocol helpers](../api/chatkit/protocol.md) ·
[Browser callback contract](update-client-during-response.md#register-the-client-tool-in-chatkitjs)

## Implement your ChatKit data store

Implement `ThreadStore` to persist threads, turn state, and transcript items.
The packaged [SQLite store](../api/chatkit/sqlite.md) implements the full
contract. A custom store can implement `claim_pending_item` for forms,
`claim_client_tool` for browser callbacks, `truncate_after` for retries, and
`delete_thread` for caller-initiated thread deletion. The base methods reject unsupported operations.
Keep supported operations atomic. Use `patch_thread` to edit saved fields and yield the result of
`ChatKitServer.update_thread` when a connected client should see an edit.
For `load_thread_items(..., include_hidden=False)`, filter the model-only items
before computing the page and its cursor. Turnspan rejects a store result
that contains either hidden item type. When a responder supplies its own
paginated thread snapshot, apply the same filter before calculating its
cursor. Turnspan can filter a complete, unpaginated snapshot directly.

Keep one current turn ID per authenticated thread. `begin_turn` saves the
trigger, supersedes the current turn, and cancels any pending callback in
one transaction. Include the keyword-only parameter `verified_attachments`
with a default of `()` in a custom store. The server passes an empty tuple
for text-only messages. A retry and a successful pending-item claim establish
their new owner in the same transaction as the history change. Validate
current ownership inside each responder write transaction. A read before
the write is insufficient because another request can take ownership
between the two operations. Keep network and model calls outside these
transactions. Yield responder events through `ChatKitServer` for fenced
SDK writes, and pass `turn.id` to any app-managed store writes that belong
to that response. A new turn on the same server instance can stop an older
responder while it waits for a model event. While forwarding transient
updates, the server checks ownership at most once per 250 ms of emitted
updates, with fresh checks at durable event boundaries. A transient frame
already in flight can still reach the browser when a newer turn takes ownership.

Use [`finish_turn_state`](../api/chatkit/turns.md#chatkit.turns.finish_turn_state)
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
can be submitted again.

For a retry, `truncate_after` returns the retained `UserMessageItem`. Before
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

Extend `ClientToolThreadStore` from `chatkit.store` to enable browser tool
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
  invocation to the server.
- Expose `load_client_tool_status` and `load_client_tool_invocation` only
  through the authorized store. From the invocation, use its
  `continuation_turn_id` with `load_turn_state` to tell whether the
  accepted callback's responder ran.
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

The packaged [SQLite store](../api/chatkit/sqlite.md) scopes history and
callbacks by authenticated owner.
Test concurrent claims and verify that cancellation and completion remain
effective after reopening durable storage. Treat the returned tool output
as client input before using it in any application decision.

### Use the packaged SQLite store

[`SQLiteThreadStore`](../api/chatkit/sqlite.md) scopes records by
`context.user_id`. Supply that ID from your authenticated application session.
Use a database file dedicated to Turnspan, which checks its schema version and
migrates the original example schema when it opens the file.

```python
from dataclasses import dataclass

from chatkit.sqlite import SQLiteThreadStore


@dataclass(frozen=True)
class RequestContext:
    user_id: str


store = SQLiteThreadStore[RequestContext]("chat.sqlite3")
```

Install the `sqlite` extra and pass `store` to your `ChatKitServer`. Each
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
checks user isolation, turn ownership, and concurrent patches. It follows
history cursors in both directions through
interleaved visible items and app and SDK context notes. Each visible item
must appear exactly once, and a browser cursor must never expose a private
item ID. Set `check_structured_input=False`, `check_retry=False`, or
`check_thread_deletion=False` for features your app leaves disabled.

For browser tools, also run `check_client_tool_store` to verify private
invocations, exact callback claims, cancellation, and visible history. It
accepts the same flags for retry and thread deletion.

Run these checks against a disposable database. Each creates a synthetic thread.
When `check_thread_deletion=False`, dispose of the database to remove it.

If your request context holds mutable state, pass a `context_factory` to each
check. It receives the visitor's template and returns a new context with the
same user and tenant identity. Two submissions from one visitor then have
separate request state. Operations within a single simulated turn share their
context. Omitting the factory reuses the supplied contexts.

```python
import pytest

from chatkit.store_checks import check_client_tool_store, check_thread_store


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
    # Include this check for stores that support browser tools.
    await check_client_tool_store(
        store, user, other_context=other, peer=peer, context_factory=new_request
    )
```

Supply independent store instances sharing the test database so the two
calls can contend across connections. The SQLite example runs those
transactions in separate workers. An adapter that calls a synchronous
driver directly on the event loop runs the calls in sequence.

Customize ID generation by overriding `generate_thread_id` and `generate_item_id` if you need external or deterministic IDs. Store metadata such as a model `last_response_id` on `ThreadMetadata` to drive your inference pipeline.

## Generate a response using your model

Install the `agents` and `sqlite` extras for this example. Bind
`AgentResponder` to the same conversation store as the server.

```python
from agents import Agent

from chatkit.agents import AgentContext, AgentResponder
from chatkit.server import ChatKitServer
from chatkit.sqlite import SQLiteThreadStore


store = SQLiteThreadStore[MyRequestContext]("chatkit.db")
assistant = Agent[AgentContext[MyRequestContext]](
    name="Assistant",
    instructions="Help the user understand their account.",
)
responder = AgentResponder(assistant, history_limit=20)
server = ChatKitServer(store, responder=responder.bind(store))
```

The responder reads recent saved items in chronological order, prepares
model input, and closes the agent stream when the response stops. A
browser-tool result resumes its captured continuation. A confirmed
approval resumes its saved run with the saved delivery mode. Keep
authentication, reviewer authorization, and tool permissions in your app.

Set `input_converter` for a converter that can be shared across requests.
If conversion needs the authenticated caller, create a converter with
`turn.context` inside your custom responder.
[Attachment and mention examples](accept-rich-user-input.md)
Set `delivery="reviewed_text"` for final text after output guardrails
pass. Choose `client_tool_continuation="responses"` when your app permits
provider-side retention and configures the originating agent to store
responses. The default browser-tool strategy replays local state.

Use the following lower-level hooks when your app owns model input, needs
per-user provider-managed conversation IDs, or handles streaming widget
actions in a custom responder.

### Prepare model input

Before you call your model, decide what conversation context you want the model to see.

#### Load thread history (recommended default)

Fetch recent items to give the model descriptive context from the thread.
For assistant messages, the default converter sends the displayed text with its
original `commentary` or `final_answer` phase when the provider supplied one.
Turnspan stores that phase with the message and omits it from the ChatKit wire
format. Messages without a recorded phase replay without the field.
The default converter omits client tool items. Native Responses replay
requires the provider's original items, including reasoning and assistant
phase when supplied. For an accepted browser result, use the saved
[client tool continuation](update-client-during-response.md#build-the-next-model-request).
[OpenAI reasoning guidance](https://developers.openai.com/api/docs/guides/reasoning#keeping-reasoning-items-in-context)

```python
items_page = await self.store.load_thread_items(
    turn.thread.id,
    after=None,
    limit=20,  # Tune this limit based on your model/context budget.
    order="desc",
    context=turn.context,
)
items = list(reversed(items_page.data))
```

- Start with the defaults: `simple_to_agent_input(items)` is a convenience wrapper around the **default** `ThreadItemConverter` (it calls `ThreadItemConverter().to_agent_input(items)` under the hood).
- Customize for your integration: some item types require app-specific translation into model input (for example: **attachments**, **tags**, and some **hidden context items**). In those cases, subclass `ThreadItemConverter` and call your converter directly instead of `simple_to_agent_input`. (If your thread includes attachments/tags and you haven't implemented the converter hooks, conversion will raise `NotImplementedError`.)

```python
from chatkit.agent_input import simple_to_agent_input
from chatkit.agents import AgentContext


# Option A (defaults):
input_items = await simple_to_agent_input(items)

# Option B (your integration-specific converter):
# input_items = await MyThreadItemConverter(turn.context).to_agent_input(items)

agent_context = AgentContext(
    thread=turn.thread,
    store=self.store,
    request_context=turn.context,
    resume_from=None,
)
```

Read client model and tool choices from `turn.input.message.inference_options`
on a `UserMessageTurn` or `RetryTurn`. Validate the choices against the
models and tools your app offers.

#### Using `previous_response_id` (OpenAI Responses API only)

The OpenAI Responses API can retrieve model-visible history from a stored
response. If your app permits provider-side storage, pass a saved response ID
as `previous_response_id` to `Runner.run_streamed()` on the next turn. You
can build descriptive context for ChatKit-only items such as widgets using
the [thread history approach above](#load-thread-history-recommended-default).
For local native replay, preserve the original model input and output items
in order. [OpenAI conversation state](https://developers.openai.com/api/docs/guides/conversation-state)

This responder handles user messages and retries. It enables provider-side
storage for the run. ChatKit saves the incoming user message before calling
`respond`, so the descriptive history fallback already includes it. If your
app also uses browser tools, handle `ClientToolTurn` with the saved
[client tool continuation](update-client-during-response.md#build-the-next-model-request).

```python
from contextlib import aclosing

from agents import ModelSettings, RunConfig, Runner

from chatkit.agent_input import simple_to_agent_input
from chatkit.agents import AgentContext, stream_agent_response
from chatkit.turns import ResponderEvent, Turn, UserMessageTurn


class MyChatKitServer(ChatKitServer[MyRequestContext]):
    async def respond(
        self, turn: Turn[MyRequestContext]
    ) -> AsyncIterator[ResponderEvent]:
        context = turn.context
        thread = await self.store.load_thread(turn.thread.id, context)
        saved_id = thread.metadata.get("last_response_id")
        if saved_id is not None:
            await self.store.patch_thread(
                thread.id,
                {"metadata_delete": ("last_response_id",)},
                context,
                turn_id=turn.id,
            )

        previous_response_id = None
        if (
            isinstance(saved_id, str)
            and saved_id
            and isinstance(turn.input, UserMessageTurn)
        ):
            previous_response_id = saved_id
            input_items = await simple_to_agent_input(turn.input.message)
        else:
            items_page = await self.store.load_thread_items(
                thread.id, after=None, limit=20, order="desc", context=context
            )
            input_items = await simple_to_agent_input(list(reversed(items_page.data)))

        agent_context = AgentContext(
            thread=thread, store=self.store, request_context=context, resume_from=None
        )
        result = Runner.run_streamed(
            assistant_agent,
            input_items,
            context=agent_context,
            previous_response_id=previous_response_id,
            run_config=RunConfig(model_settings=ModelSettings(store=True)),
        )

        async with aclosing(stream_agent_response(agent_context, result)) as events:
            async for event in events:
                yield event
        if result.is_complete and not result.interruptions and result.last_response_id:
            await self.store.patch_thread(
                thread.id,
                {"metadata_set": {"last_response_id": result.last_response_id}},
                context,
                turn_id=turn.id,
            )
```

`result.last_response_id` becomes available as the runner receives model
responses. Save it after the model stream finishes, while your responder
still owns the turn. The fenced patch prevents an older responder from
overwriting a newer turn's checkpoint. If the provider
reports that the saved response is no longer retrievable, a fresh user-message
run can use descriptive thread context or the original input and output
history available to your app. Resuming a browser tool requires its matching
continuation. Only retry automatically if nothing has been sent to the client
and no tools have taken action.

### Prepare workflow progress

Choose the workflow state before `Runner.run_streamed` schedules the agent
run. For a fresh run, pass `resume_from=None` when building the context, as
in the examples above. Tools can still start, update, and finish progress
during that run. The stream helper does no history lookup for workflow
discovery.

To continue saved progress, use your server's continuation state to verify
that the operation can still resume and obtain its exact workflow item ID.
The following example assumes your application already authorized and
verified that association. It loads the item through the thread store
before starting the agent.

```python
from agents import Runner

from chatkit.agents import AgentContext
from chatkit.errors import InvalidOperationError
from chatkit.models import WorkflowItem

saved_workflow = await self.store.load_item(
    turn.thread.id, workflow_item_id, context=turn.context
)
if not isinstance(saved_workflow, WorkflowItem):
    raise InvalidOperationError("The saved item is not a workflow.")

agent_context = AgentContext(
    thread=turn.thread,
    store=self.store,
    request_context=turn.context,
    resume_from=saved_workflow,
)
result = Runner.run_streamed(assistant_agent, input_items, context=agent_context)
```

You can also pass a verified `WorkflowItem` your server has already loaded.
Keep the association in durable application storage if it needs to survive a
restart. Handle missing or stale continuations before starting the agent.
When the run updates the resumed workflow, the client receives changes under
the original item ID.

This choice controls displayed workflow progress. Prepare model input
independently using the history or provider continuation approach you chose.

### Run inference and stream events

Run your agent and yield its `ResponderEvent` stream to ChatKitServer.
`stream_agent_response` yields both browser events and persistence requests
for open workflow progress. The server saves progress under the current
turn ID.

```python
from contextlib import aclosing

from agents import (
    InputGuardrailTripwireTriggered,
    OutputGuardrailTripwireTriggered,
    Runner,
)
from chatkit.agents import stream_agent_response
from chatkit.events import ErrorEvent

result = Runner.run_streamed(
    assistant_agent,
    input_items,
    context=agent_context,
)

try:
    async with aclosing(stream_agent_response(agent_context, result)) as events:
        async for event in events:
            yield event
except InputGuardrailTripwireTriggered:
    yield ErrorEvent(message="We blocked that message for safety.")
except OutputGuardrailTripwireTriggered:
    yield ErrorEvent(
        message="The assistant response was blocked.",
        allow_retry=False,
    )
```

To stream events from a server tool during the same turn, use `ctx.context.stream(...)` inside the tool:

```python
from agents import RunContextWrapper, function_tool
from chatkit.agents import AgentContext
from chatkit.events import ProgressUpdateEvent


@function_tool()
async def load_document(ctx: RunContextWrapper[AgentContext], document_id: str):
    await ctx.context.stream(
        ProgressUpdateEvent(icon="document", text="Loading document...")
    )
    return await get_document_by_id(document_id)
```

`stream_agent_response` forwards these events alongside assistant text and tool updates. To call a browser callback from an agent tool, use [`request_client_tool`](update-client-during-response.md#define-a-client-tool-in-your-agent).

### Deliver reviewed text

For a chat that promises to check an answer before a visitor can see or reload
it, configure an Agents SDK output guardrail on the agent that produces the
final answer or on its `RunConfig`. Select reviewed delivery when forwarding
that run.

```python
async with aclosing(
    stream_agent_response(agent_context, result, delivery="reviewed_text")
) as events:
    async for event in events:
        yield event
```

The visitor receives one completed assistant item containing the exact string
that passed review. A successful empty answer adds no assistant item.
If a check rejects, raises an error, or is cancelled, the candidate stays out
of the ChatKit response and transcript. The adapter requires a successful
output guardrail result for the final text. A run without one fails.

Output guardrails inspect the final answer. Reviewed delivery discards
intermediate commentary, progress, citations, widgets, and other app events.
Use ordinary streaming for interactive browser tool handoffs. Model calls,
server tool side effects, SDK session storage, and tracing each follow
their own policies. [OpenAI's output guardrails](https://openai.github.io/openai-agents-python/guardrails/#output-guardrails)

### Save structured tool results after a turn

Use the same `AgentContext` for the run and the ChatKit stream. Inside a tool,
`ctx.context.thread.id` gives you the current ChatKit thread ID. Extend the
context to hold structured output until the turn finishes. The example below
keeps one feedback record per user message.

```python
from agents import Agent, RunContextWrapper, Runner, function_tool
from pydantic import BaseModel

from chatkit.agents import AgentContext


class Feedback(BaseModel):
    summary: str


@dataclass
class FeedbackRequestContext(MyRequestContext):
    feedback: Feedback | None = None


class FeedbackContext(AgentContext[FeedbackRequestContext]):
    feedback: Feedback | None = None


formatter = Agent[FeedbackContext](
    name="Feedback formatter",
    instructions="Summarize the user's feedback in one sentence.",
    output_type=Feedback,
)


@function_tool(failure_error_function=None)
async def collect_feedback(ctx: RunContextWrapper[FeedbackContext], text: str) -> str:
    """Collect feedback the user shared in this turn."""
    formatted = await Runner.run(formatter, text, context=ctx.context)
    ctx.context.feedback = formatted.final_output_as(
        Feedback, raise_if_incorrect_type=True
    )
    return "Feedback collected."


feedback_agent = Agent[FeedbackContext](
    name="Assistant",
    instructions="Call collect_feedback when the user shares feedback.",
    tools=[collect_feedback],
)
```

Pass a `FeedbackRequestContext` to `server.process`. Supply
`self.feedback_repository` from your application with an async `upsert`
method. Use a unique key of user ID, thread ID, and source message ID so
retrying the same message updates its existing record.

```python
from contextlib import aclosing

from chatkit.agent_input import simple_to_agent_input
from chatkit.agents import stream_agent_response
from chatkit.turns import ResponderEvent, RetryTurn, Turn, TurnOutcome, UserMessageTurn


class FeedbackChatKitServer(ChatKitServer[FeedbackRequestContext]):
    async def respond(
        self, turn: Turn[FeedbackRequestContext]
    ) -> AsyncIterator[ResponderEvent]:
        thread, context = turn.thread, turn.context
        items_page = await self.store.load_thread_items(
            thread.id, after=None, limit=20, order="desc", context=context
        )
        input_items = await simple_to_agent_input(list(reversed(items_page.data)))
        agent_context = FeedbackContext(
            thread=thread, store=self.store, request_context=context, resume_from=None
        )
        result = Runner.run_streamed(feedback_agent, input_items, context=agent_context)

        async with aclosing(stream_agent_response(agent_context, result)) as events:
            async for event in events:
                yield event

        if (
            result.is_complete
            and not result.interruptions
            and result.final_output is not None
        ):
            context.feedback = agent_context.feedback

    async def on_turn_finished(
        self, turn: Turn[FeedbackRequestContext], outcome: TurnOutcome
    ) -> None:
        if (
            outcome is TurnOutcome.COMPLETED
            and isinstance(turn.input, (UserMessageTurn, RetryTurn))
            and turn.context.feedback is not None
        ):
            await self.feedback_repository.upsert(
                user_id=turn.context.user_id,
                thread_id=turn.thread.id,
                source_message_id=turn.input.message.id,
                feedback=turn.context.feedback,
            )
```

The completion hook writes feedback only for a successful turn with a source
user message. ChatKit reports cancellations, guardrail errors, and turns
waiting for client input separately.

This example builds on Jao Garcia's persistence question. [Upstream issue #120](https://github.com/openai/chatkit-python/issues/120)

## Next: add features

- [Let users browse past threads](browse-past-threads.md)
- [Accept rich user input](accept-rich-user-input.md)
- [Let users pick tools and models](let-users-pick-tools-and-models.md)
- [Pass extra app context to your model](pass-extra-app-context-to-your-model.md)
- [Update the client during a response](update-client-during-response.md)
- [Build interactive responses with widgets](build-interactive-responses-with-widgets.md)
- [Add annotations in assistant messages](add-annotations.md)
- [Stream generated images](stream-generated-images.md)
- [Keep your app in sync with ChatKit](keep-your-app-in-sync-with-chatkit.md)
- [Let your app draft and send messages](let-your-app-draft-and-send-messages.md)
- [Handle feedback](handle-feedback.md)
- [Prepare your app for production](prepare-your-app-for-production.md)
