# Respond to a user message

## Build and run your ChatKit server

Pass an Agents SDK agent and a conversation store to `Server`. In this
example FastAPI accepts requests from the ChatKit web component and SQLite
persists conversations. Install the [`fastapi` and `sqlite` extras](pin-the-fork.md#choose-install-extras).
Configure your model provider's credentials on the server before sending
a message. Your app chooses the model on the agent. This example uses
the same model as the [model demo](../quickstart.md#generate-model-responses).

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
    name="Assistant",
    model="gpt-6.2-sol",
    instructions="Answer the user's question clearly.",
)
store = SQLiteThreadStore[RequestContext]("threads.db")
server = Server(agent, store=store)
```

Your endpoint authenticates the caller and supplies a fresh request context.
An agent tool can read it from `ctx.context.request_context`. Register server
tools, handoffs, instructions and guardrails directly on the SDK agent.

### Wire ChatKit to your web framework

Expose a single `/chatkit` endpoint. Use the `server` and `RequestContext`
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

The [FastAPI adapter](../api/turnspan/fastapi.md) returns JSON or a stream
of server-sent events (SSE). After the stream starts, an error can arrive
as an event even when the HTTP status is 200. Use the `X-Request-ID`
header to find [related diagnostics](troubleshoot.md).

### How request context flows into ChatKit

Use the same request context type for `Server` and the store. Build its
authorization fields from the authenticated session. Treat request body
metadata as client input. Read the context from `turn.context` in turn hooks
and from the `context` argument in store methods.

For [custom HTTP delivery](http-delivery.md#own-custom-http-delivery),
pass `parse_request(body)` and the context to `server.process`. An accepted
`StreamingResult` exposes `thread_id` and `turn_id` before the first event.
Use the [protocol encoders](../api/turnspan/protocol.md) to preserve the
[browser callback format](update-client-during-response.md#register-the-client-tool-in-chatkitjs)
in both streamed events and saved items. [Close the stream](../concepts/thread-stream-events.md#closing-a-stream)
on exit.

### Prevent duplicate sends from Python

When an app might resubmit a command after a timeout, generate an opaque key
such as `uuid4().hex` once and save it with the command. Pass
`operation_key=key` to `Server.execute` for `CreateThread`, `AddUserMessage`
or `StreamWidgetAction`. Reuse it only for a retry of that exact command.
A deliberate second send gets a fresh key, even if the text is identical.
ChatKit's browser protocol is unchanged. Unkeyed sends each start a turn.

```python
from turnspan.server import StreamingResult


async def send(server, command, context, key, deliver):
    result = await server.execute(command, context, operation_key=key)
    assert isinstance(result, StreamingResult)
    async with result:
        if result.replayed:
            # Reload the original turn. Only its first stream may run it.
            assert result.thread_id and result.turn_id
            return await server.execution_status(
                result.thread_id, result.turn_id, context
            )
        async for event in result:
            await deliver(event)
```

A duplicate returns the original thread and turn IDs and a snapshot in
`final_state`. It emits no events and never takes ownership. Closing a receipt
leaves the original stream alone. A receipt can describe work that failed,
was abandoned or still needs verification. Check the saved outcome before
taking further action. Each delivery has its own diagnostic `request_id`.

Keys are nonblank strings of up to 256 characters. Use JSON-compatible inputs.
Changing the operation, target thread or payload under the same key raises
`ConflictError`. SQLite stores digests scoped to the authenticated user and
removes the binding when the thread is deleted. A repeated creation request
after deletion can create a fresh thread.

A custom store supporting keys must implement `load_operation` and check the
same binding inside `begin_turn` before any write. Save the binding with
admission in one transaction. Concurrent callers can both reach preparation
before either commits. Keep preparation hooks safe to repeat and protect
external tool effects with their own operation identifiers.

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
identity, timestamp and verified attachment IDs in the same order.
Raise [`InvalidOperationError`](../api/turnspan/errors.md) to reject it
before saving the message, binding attachments, replacing the active turn
or calling the model. Use `InvalidOperationError.public("Choose a different file.")`
to supply a safe HTTP 422 message. The callback also checks each live
correction before it enters the queue. It does not run on a message retry.

On a retry, Turnspan converts the saved message under the current caller's
permissions **before** replacing the old answer. For a new message, [input
conversion](../api/turnspan/agent_input.md) runs **after** acceptance.

Agents SDK input guardrails execute inside the run, after Turnspan accepts the
user's message. A parallel check can fail after the visitor sees streamed
text. Set `@input_guardrail(run_in_parallel=False)` to wait for the check
before the first model call. The submitted message is already in the thread.
A failed run does not advance completed model history.

Turnspan gives each input check on the starting agent and `RunConfig` a
private copy of the structured messages. One check can redact text for its
own analysis without hiding that text from another check. The SDK isolates
handoff history and converted live messages. Checks still share application
context. Keep shared state read-only.

A nested `Agent.as_tool` can start its own run with a custom input builder.
For structured lists, wrap its own checks before creating the tool, including
any checks in its private `RunConfig`.

```python
from turnspan.agents import isolate_input_guardrail

child.input_guardrails = [
    isolate_input_guardrail(check) for check in child.input_guardrails
]
```

A tool that requires [human approval](tool-approvals.md) can pause only
after its required input checks succeed. A review cannot override an
unfinished check.

A guardrail can reject input or fail to complete. For example, a timeout
in the checking service calls for [verifying the outcome](troubleshoot.md#investigate-by-operation)
before repeating the request. It tells you nothing about whether the input
passed the check.

Use `prepare_user_message` when a check must prevent storage. For example,
call your app's PII detector there if the original message must remain
outside the transcript. Turnspan uses the Agents SDK's built-in guardrails.
It has no dependency on `openai-guardrails` or Presidio.

### Keep input and pauses tied to a turn

Submit each user message through the server. A live Agents SDK
`RunConfig.input_queue` belongs to a single run. A server can serve many
users, so it rejects a shared queue at construction. It also takes a shallow
copy of the run configuration. Set the options before creating the server.

Turnspan can resume a tool approval. Resuming inference after a provider
deadline would require a separate policy for time and spending limits.
Leave persistent reasoning off. Turnspan rejects that model setting. If a
provider still returns a checkpoint, the turn fails at `validate_policy`
without committing a final reply or advancing model history. Streaming
clients may already have seen partial output. Check for tool side effects
before starting a new run.

### Correct a running agent

Enable `live_input=True` to accept text corrections while an agent is working.
Use the same agent, preparation policy and store on every worker. SQLite
includes a [turn-scoped queue](../api/turnspan/sqlite.md). A custom store
must implement `LiveInputStore` and check ownership in the write transaction.

```python
server = Server(agent, store=store, live_input=True)


async def redirect(
    thread_id: str, turn_id: str, text: str, message_id: str, context: RequestContext
) -> str:
    return await server.steer(thread_id, turn_id, text, context, message_id=message_id)
```

Call `redirect` from a separate authenticated app endpoint. Derive `context`
from the current caller. Use `StreamingResult.thread_id` and `.turn_id`
from the original request. The FastAPI adapter also sends these IDs on new
streams as `X-Turnspan-Thread-ID` and `X-Turnspan-Turn-ID` when enabled.
Percent-decode each header once. Cross-origin apps need to expose these
headers to their frontend. The headers identify an attempt. A correction
can arrive before the agent starts or after it stops accepting input.

- Send nonblank text up to 64 KiB in UTF-8. Assign a stable message ID
  of 1–128 UTF-8 bytes per correction. Reuse it only for a retry of the
  same text on the same turn. Keep preparation and conversion deterministic
  because they run again. The converter must return one user text message.
- A returned ID confirms queuing. The SDK may interrupt a safe model
  request, wait for an answer or defer input. An interrupted call can still
  cost money. Tools can finish and streamed output can already be visible.
  For providers emitting standard Responses events, a replacement
  `response.created` retracts the interrupted response’s text and
  [generated images](stream-generated-images.md). A visitor may already
  have seen them. Queued corrections preserve completed responses.
  Use [reviewed delivery](#deliver-reviewed-text) to withhold draft text.
- The SDK checks corrections before applying them. If a correction
  interrupts the first request after a handoff, the SDK can repeat the
  destination guardrails. Keep input checks free of side effects.
- A completed local exchange preserves applied input in private model
  history. This app action adds no ChatKit message or new turn. Display
  its status in your own UI. Send a normal message if it belongs in
  the transcript.
- After an uncertain response, a pause or a worker failure, inspect the
  original queue on the server with
  `await store.live_input_queue(thread_id, turn_id, context, producer=False).inspect_recovery()`.
  Protect this data like conversation history. Pending entries are unread.
  Reconcile applying entries with saved state and tool effects. An active
  owner may have crashed. Confirm the worker stopped before SDK recovery.
  A correction never follows a new turn automatically. Never retry an
  uncertain effect just because the queue is empty.

### Observe the turn outcome

Pass an async `on_turn_finished(turn, outcome)` callback to record the outcome
of a turn that started running. A visitor can disconnect after seeing only
part of an answer. A pending form, browser tool or [tool approval](tool-approvals.md)
can produce `TurnOutcome.WAITING`. Cancelling a running turn normally
produces `CANCELLED`. A reply that was already committed can still yield
`COMPLETED`. Use `turn.id` to identify the [attempt](execution.md#find-the-right-attempt) and
[`current_request_id()`](../api/turnspan/diagnostics.md) for the request.

If a storage failure prevents the turn from settling, Turnspan cannot confirm
the outcome and skips the callback. Monitor the `finish_turn` diagnostic for
this case. A failure inside the callback is logged as `on_turn_finished` after
settlement. [Production diagnostics](prepare-your-app-for-production.md#monitor-your-chatkit-endpoint)

For monitoring, register the synchronous [`on_request_finished` callback](../api/turnspan/diagnostics.md)
as well. It covers requests without a running turn, such as a rejected
message or a thread lookup. Its delivery fields help distinguish a saved
answer from one that reached the HTTP server.

### Pause for tool approval

For a server tool that needs human authorization, pause before the tool
runs. Your app shows a safe summary, collects decisions and starts a new
turn from the saved checkpoint. See [Pause for tool approval](tool-approvals.md)
for the review endpoints and recovery after a restart.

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
value from the browser. [Human approval](tool-approvals.md) of a server tool
works with both policies.

Output review cannot undo actions a tool has already taken. A widget action
that yields `TextReply` publishes the app’s own text
directly. Apply any required content checks in that handler. A widget action
that [returns `RunAgent`](../concepts/actions.md#hand-off-to-the-agent) uses
the configured agent and its output guardrails. The optional `before`
updates are app output and bypass model review.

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
[attachment guide](upload-files.md), and [runnable agent
example](../examples/model_quickstart.py).
