# Model memory

Turnspan keeps two histories for each authorized thread. The browser reads
messages, widgets and other display items from the transcript. The agent receives
native SDK input from completed model exchanges. Each exchange can include the
user's input, assistant messages, tool calls, their results, and replayable
model output. A later question can use a tool result even when the visible
reply simply said “Saved.”

## Continue a thread

The server uses local model memory by default. On the next turn it combines
the selected exchange history with the new input. The SDK can send these items
to the model again. Set `max_exchanges` to a positive integer to limit how many
whole exchanges are included. An exchange can contain several model calls and
a large tool result. The limit leaves older data in the store and does
not guarantee a token budget. Size tool outputs accordingly.

## Keep tool results distinct

Suppose a sensor reads 20 degrees in the morning and 24 in the afternoon.
Both readings can be in the store while the next model request contains
only 24. The Agents SDK can treat a second result with the same function
call ID as a correction to the first.

Give each independent call a new ID, even across turns and even when its
arguments and result match an earlier call. Preserve the original ID when
replaying that call or correcting its result. A new response ID, output
item ID or browser item ID cannot distinguish two calls for the SDK.

To check a provider or gateway, use a synthetic, read-only tool.

1. Call it three times in separate turns. Use two equal readings and one
   different reading. Check that the adapter preserves three distinct IDs.
2. Reopen the thread and ask a follow-up with local memory and all three
   exchanges in scope. Compare the stored pairs with the outgoing request.
   Each result should still match its call and original question.
3. Repeat with streaming enabled. For parallel Chat Completions calls,
   each call needs its own index within a choice. Keep the same index on
   every fragment, even when calls finish out of order.
4. Correct a single output under its original ID. Only that reading should
   change. Avoid assigning new IDs during replay.

Use the [request completion count](../api/turnspan/diagnostics.md#interpret-completion)
to investigate possible ID reuse without logging tool data.

## Retry a message

The store orders messages when it accepts them. If one message waits for
an input check, another can finish first. Each accepted message records its
original model predecessor in the same transaction. The server resolves
the selected input before replacing a branch. If another turn wins during
that check, the retry is rejected. Reload the thread before trying again.

A retry builds a **candidate reply** using the selected message’s original
model history. The previous answer and later messages remain available on
reload. The candidate can stream and pause for an approval, a form or a
browser tool. The store keeps these requests available across restarts.

- **On success**, Turnspan replaces the later messages and their private
  model exchanges together. Reload to see the new branch.
- **On failure, cancellation or replacement by another turn**, the previous
  branch stays available. Discard provisional UI output and reload the
  thread. An earlier tool may already have acted. Check its result before
  repeating an operation with external consequences.

An accepted retry still supersedes the previous turn and cancels its pending
browser call. A failed retry cannot reactivate that call or restore the
previous turn’s authority to resume an approval. [External action receipts](../guides/execution.md#track-external-writes)
survive the branch change.

When an SDK handoff
filter rewrites prior context, Turnspan starts replay from the rewritten
history. Retrying a message from before that handoff restores the earlier context.

Each new message starts with the server's configured agent. A handoff chooses
the specialist for that run. Resuming an approval restores the paused SDK run,
including its active agent.

## Control what the agent can reuse

For a new message, Turnspan runs the optional `prepare_user_message` check
before saving the message and `InputConverter` afterward. A retry skips
`prepare_user_message` and converts the saved message before replacing later
replies. Check access to files and tagged entities for the current caller in the converter.
If a required file is unavailable, [raise an error](../guides/upload-files.md#convert-attachments-to-model-input)
so the retry leaves the branch intact.

Earlier completed exchanges contain what the converter sent. Deleting an
attachment blocks a retry of that message but leaves previously copied file
content and URLs in model history. Avoid storing short-lived credentials in
model input. Use per-run instructions or tools for data that requires a fresh
access check. Editing a widget or saving a hidden context item does not add
a model instruction.

Use `RunConfig.call_model_input_filter` to change what the model sees on
one request. For example, a filter can shorten a structured tool result
to a summary. The original result stays in local
history and can appear in a later unfiltered request. If the app must
never store a field, remove it before the tool returns its result.

## Set provider options

Turnspan checks settings after applying `RunConfig` overrides to the
starting agent and handoff targets. Check independent SDK runs inside
tools, including `Agent.as_tool()`, separately. Keep the following fields out of `extra_args` and `extra_body`, including
an `extra_body` nested in `extra_args`.

| Fields | Where to configure them |
| --- | --- |
| `store`, `reasoning`, `tool_choice` | Set these directly on `ModelSettings`. |
| `model`, `instructions`, `tools` | Configure the agent. A raw tool list can silently replace all registered tools. |
| `input`, `messages`, `previous_response_id`, `conversation`, `stream` | Choose the server’s memory and delivery settings. Turnspan supplies the checked input and the correct parent. |

Turnspan rejects `background=True` and persistent reasoning because a
request worker cannot resume detached work. Other provider options such
as metadata still pass through.

## Continue from an OpenAI Responses ID

Set `memory="responses"` on a server using the OpenAI Responses API when your
application permits the provider to store responses. Turnspan enables response
storage for this configuration. Each eligible new request sends its new input
and the stored response ID for the correct parent. Turnspan still keeps a
private local exchange for restarts and replay. Local memory controls the
history Turnspan supplies. Configure provider storage and tracing separately
according to the data your app sends. After switching a thread from
local to provider history, the first request sends its local context to
establish a provider parent.

This mode requires a compatible Responses model, response storage, and a
configuration without output guardrails. Use local memory for reviewed text
and local exchange limits. Also use local memory for handoffs that filter or
replace earlier inputs. Turnspan checks declared agents at setup and checks a
dynamically selected agent before its model call. A completed run
needs a valid response ID to save its provider history. If the provider
rejects a saved parent, check whether any external tool already
acted before retrying with local memory. Manage deletion of provider records
separately from deletion of local threads.

## Approvals, callbacks and cancellation

An [approval checkpoint](../guides/tool-approvals.md) saves one paused SDK run.
The app authorizes the reviewer before the server accepts a decision. A new
server instance can restore the run and save the completed exchange with its
tool result.

When a browser tool pauses a run, Turnspan saves the in-progress exchange
once in the private invocation. Earlier completed exchanges stay in the
thread's model history. The browser's answer fills in one tool result. If
another tool ran in the same step, its result stays in the exchange. Even
several browser calls in a row count as one exchange for `max_exchanges`
when the reply completes.

The [callback setting](../guides/update-client-during-response.md#build-the-next-model-request)
controls how Turnspan resumes that exchange. Saving a smaller callback record
does not reduce the context sent to the model during local replay.

A turn can publish private history only while it owns the thread. Rejected
candidate output and unfinished runs stay outside subsequent model inputs.
Before publishing the final assistant item from a completed SDK run, Turnspan
saves the item and its native exchange together. Queued progress updates and
client effects can still arrive before the final `thread.item.done`. A disconnect
at that event leaves the reply available to the next model turn after a restart.
Streaming text deltas still reach the browser as they arrive. The browser may retain
partial streamed text from a cancelled turn. On the next request, the agent
continues from the last committed exchange. Cancellation adds no model
instruction.

A tool can change external state before the database records a reply.
[Track external writes](../guides/execution.md#track-external-writes) so
you can verify the result before repeating the action.

## Storage and upgrades

The packaged SQLite store keeps native model items outside browser pagination.
Deleting the thread removes its native exchanges, retry anchors and private
checkpoints. Custom stores must scope history to the caller, commit new
history with a successful reply, and restore the original predecessor on retry.
Run the [thread store checks](../guides/custom-store.md#check-your-apps-store)
against a disposable database to exercise the private-history contract.

For a database from before Turnspan 23, [rehearse the schema 5 upgrade](../migrations/22-to-23.md#switch-writers-together)
on a copy before switching writers. For databases from Turnspan 15 or earlier, also
[check the transcript order](../migrations/15-to-16.md#upgrade-a-sqlite-database).
For Turnspan 14 or earlier, review [how private history starts](../migrations/14-to-15.md#migrate-existing-threads).
