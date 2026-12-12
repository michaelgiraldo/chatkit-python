# Respond to a user message

## Build and run your ChatKit server

Create an Agents SDK agent and give it a Turnspan server and a conversation
store. Expose a FastAPI route for requests from the ChatKit web component.
Install the `fastapi` and `sqlite` extras to follow this example.
[Choose install extras](pin-the-fork.md#choose-install-extras)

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

### Wire ChatKit to your web framework

Expose a single `/chatkit` endpoint. Install the `fastapi` extra to use the
adapter with your `Server` instance. Use the `server` and `RequestContext`
created above. Supply your app's `get_current_user_id` dependency to
authenticate each request.

```python
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response

from turnspan.fastapi import process_request

app = FastAPI()


@app.post("/chatkit")
async def chatkit_endpoint(
    request: Request,
    user_id: Annotated[str, Depends(get_current_user_id)],
) -> Response:
    context = RequestContext(user_id=user_id)
    return await process_request(server, request, context)
```

The adapter serves JSON or an SSE stream. It returns HTTP 400 for malformed
JSON, HTTP 422 for an invalid or unsupported operation, HTTP 404 for a
missing resource, and HTTP 409 for a conflict with the current thread state.
Unexpected operation failures before streaming return a generic HTTP 500.
Use the `X-Request-ID` header to find [related diagnostics](troubleshoot.md).
Once streaming begins, execution failures can reach the client as SSE error events.
[FastAPI adapter reference](../api/turnspan/fastapi.md)

For custom HTTP delivery, pass the parsed ChatKit request to `server.process(parsed_request, context)`
and handle the result in your endpoint. For an accepted turn,
`StreamingResult.thread_id` and `StreamingResult.turn_id` are available before
the first event. You can return a `ChatKitStreamingResponse` subclass for custom
event handling with Turnspan's SSE encoding and disconnect cleanup.
[Custom HTTP delivery](prepare-your-app-for-production.md#own-custom-http-delivery)

### Use the packaged SQLite store

Install the `sqlite` extra to use `SQLiteThreadStore` as in the example
above. Pass an authenticated `user_id` in each request context. The store
scopes records to that user and checks its schema when it opens the file.
Use a dedicated database on the same host as the application.

SQLite operations run in worker threads. Waiting for a database lock leaves
the event loop available, and an in-flight write can finish while its caller
is cancelling. To use another database, follow
[Implement a custom conversation store](custom-store.md).

### Prepare new messages before saving them

Pass an async `prepare_user_message(thread, proposed_message, context)` callback
to enrich or reject incoming messages. Return a message with its original
identity, timestamp and verified attachment IDs. Raise `InvalidOperationError`
to reject it before persistence, attachment binding, supersession or inference.
Use `InvalidOperationError.public("Choose a different file.")` to supply
a safe HTTP 422 message. Other exception text stays private in the adapter.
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
by the authenticated owner, thread, and turn. If saving fails, Turnspan checks the durable turn state. A confirmed
`WAITING` turn can resume even if the acknowledgment was lost. When there
is no saved checkpoint, verify the state before repeating any action.

Authenticate and authorize the reviewer in your application before showing
the pending calls and again before accepting decisions. Pass the waiting
thread and turn IDs to `server.pending_reviews`. This Python method checks
the store scope and verifies each review ID against the saved tool call.
It works after a restart and leaves the turn waiting.

Supply a synchronous formatter that describes the action in plain text.
For example, two calls to the same tool might apply different labels. This
formatter selects a display name from an allowlist and omits any other
arguments.

```python
import json

from turnspan.turns import ToolReview


def describe_label(call: ToolReview) -> str:
    if (
        call.agent_name != "Assistant"
        or call.tool_name != "label"
        or call.tool_namespace is not None
        or not call.arguments
    ):
        raise ValueError("Unknown action")
    value = json.loads(call.arguments)["value"]
    return {"alpha": "Apply label A", "beta": "Apply label B"}[value]


async def list_reviews(
    thread_id: str, approval_turn_id: str, context: RequestContext
) -> dict[str, str]:
    return await server.pending_reviews(
        thread_id, approval_turn_id, context, summarize=describe_label
    )
```

The result maps each Turnspan review ID to the text your formatter returned.
Show those summaries in your authorized review UI. Keep the private
`ToolReview` and SDK checkpoint out of responses and logs. Treat arguments
as untrusted input. A formatter that raises or returns anything other than
nonempty text causes `InvalidOperationError`, leaving the review pending.

Collect one boolean per review ID. Keep each decision with its ID even if
your UI reorders the rows. Separate calls can share a tool name or provider
call ID. Use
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
from turnspan.errors import ConflictError
from turnspan.turns import TurnState


async def submit_review(
    thread_id: str,
    approval_turn_id: str,
    decisions: dict[str, bool],
    context: RequestContext,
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

### How request context flows into ChatKit

`Server[TContext]` and the storage interfaces use a request context type
you choose. Construct it per request and pass it to `server.process`. Read it
from `turn.context` in the turn hooks and from the `context` argument in your
store methods.

```python
from turnspan.protocol import parse_request

context = RequestContext(user_id=authenticated_user_id)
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

## Generate a response using your model

Turnspan passes the current input and its authorized private history to the
Agents SDK. Each successful exchange preserves replayable native items,
including private function calls and results. Opening an old thread reads the
browser transcript. Retrying an earlier question selects its original parent.
See [Model memory](../concepts/model-memory.md) for retention, context limits,
and provider-managed response IDs.

### Deliver reviewed text

Pass `delivery="reviewed_text"` to `Server` and keep both `memory` and
`client_tool_continuation` set to `"local"`. Add an output guardrail to
`RunConfig` or to each agent that can produce the final reply. The constructor
rejects either Responses setting. It also rejects configurations where no
agent can review the output. A handoff callback can choose the final agent at
run time. Turnspan sends only final text that passed review for that agent.
A failed check retains no candidate in completed model memory.
When continuing a saved approval, the worker must support the original
delivery policy. A configuration error leaves the accepted turn available
for a correctly configured worker.

Use streaming delivery for live citations, images, or tools that return a
value from the browser. Human approval of a server tool works with both policies.

A server tool can act before the agent writes its final reply. If a tool
sends an email that requires approval, require approval on the tool before it
sends. A widget action that yields `TextReply` publishes the app’s own text
directly. Apply any required content checks in that handler. A widget action
that yields `RunAgent` uses the configured agent and its output guardrails.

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
