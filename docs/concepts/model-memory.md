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
a large tool result, so this setting measures interactions rather than tokens.
Choose a model context budget appropriate to your tool outputs.

The store orders messages when it accepts them. If one message waits for
an input check, another can finish first. Each accepted message records its
original model predecessor in the same transaction. The server resolves
the selected input before replacing a branch. If another turn wins during
that check, the retry is rejected. Reload the thread before trying again.

An accepted retry restores that predecessor and discards the later branch.
A new server instance can continue the thread from the same database. When an SDK handoff filter
rewrites prior context, the normalized handoff result becomes the replay
boundary. Retrying before that handoff restores the earlier context.
Each new message starts with the server's configured agent. A handoff chooses
the specialist for that run. Resuming an approval restores the paused SDK run,
including its active agent.

Use a request-scoped `InputConverter` to resolve attachments or tagged
entities when admitting model input. For authorization-sensitive information,
resolve the selected message's references using the current caller, including
on retry. Earlier completed exchanges already contain what the converter sent.
Deleting an attachment prevents a fresh run of that message. It does not
remove file content or URLs previously copied into model history. Choose stable,
authorized references and avoid storing short-lived credentials in model input.
Use per-run instructions or tools for data that requires a fresh access check. Updating a UI widget or saving
a hidden browser item does not add a new model instruction.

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
dynamically selected agent before its model call. A completed run needs a valid response ID to save its provider history. If
the provider rejects a saved parent, check whether any external tool already
acted before retrying with local memory. Manage deletion of provider records
separately from deletion of local threads.

## Approvals, callbacks and cancellation

An approval checkpoint saves one paused SDK run. A reviewer authorizes the
decision in the application before the server claims it. The restarted server
restores the native run and saves the completed exchange with its tool result.
A browser tool callback supplies data to its original invocation. Its public
item carries display information. Private state accounts for function calls,
sibling tool results and the originating exchange when the callback resumes.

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

A tool can change external state before the database records a reply. Give
such tools their own idempotency and reconciliation strategy.

## Storage and upgrades

The packaged SQLite store keeps native model items outside browser pagination.
Deleting the thread removes its native exchanges, retry anchors and private
checkpoints. Custom stores must scope history to the caller, commit new
history with a successful turn, and restore the original predecessor on retry.
Run the thread store checks against a disposable database to exercise the
private-history contract.

For existing databases, [rehearse the SQLite upgrade](../migrations/15-to-16.md#upgrade-a-sqlite-database)
before switching writers. If you are coming from Turnspan 14 or earlier,
also review [how private history starts](../migrations/14-to-15.md#migrate-existing-threads).
