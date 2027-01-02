# Pause for tool approval

Require approval on a tool when a person must authorize it **before it runs**.
For example, use `@function_tool(needs_approval=True)` on an Agents SDK
function tool. Reviewing the final answer would be too late to prevent a
tool from changing data.

Start with the [server setup](respond-to-user-message.md) and its `server`,
`store` and `RequestContext`. Register the tool on the agent and use an
[`ApprovalThreadStore`](custom-store.md#store-pending-tool-approvals).
Your app supplies the review UI and authenticated endpoints. The Python
methods below are separate from the ChatKit request protocol.

## Check the input before review

The agent's input guardrails and the human reviewer answer different
questions. A guardrail can check whether the request is allowed. The
reviewer decides whether to perform the proposed action.

If a required parallel input check is cancelled, Turnspan fails the turn
before it offers a review. A nested agent tool must also satisfy its own
input checks. To finish a check before the first model call, configure
`@input_guardrail(run_in_parallel=False)`. To check a message before saving
it, use [`prepare_user_message`](respond-to-user-message.md).

## Identify the waiting turn

When the SDK pauses for approval, Turnspan saves the private checkpoint
and marks the original turn `WAITING` in one store transaction. The
[SQLite store](../api/turnspan/sqlite.md) scopes both records by the
authenticated owner, thread and turn.

Capture `turn.thread.id` and `turn.id` in
[`on_turn_finished`](respond-to-user-message.md#observe-the-turn-outcome).
Forms and browser tools can also leave a turn waiting. Read
[`server.execution_status`](execution.md#choose-the-next-step) and check
for `NextStep.ANSWER` and `WaitReason.APPROVAL` before displaying a review.

If a write times out, Turnspan tries to read the saved state. A current
approval with a checkpoint can resume even if the acknowledgment was lost.
A historical `WAITING` record can already have a successor.

## Show safe summaries

Authenticate and authorize the reviewer in your application before showing
the pending calls and again before accepting decisions. Pass the waiting
thread and turn IDs to `server.pending_reviews`. This Python method checks
the store scope and verifies each review ID against the saved tool call.
It works after a restart and leaves the turn waiting.

`ToolReview.arguments` holds the submitted text. For example, a request
can omit a `dry_run` flag that defaults to `False`. To show that the tool
will make a real change, read `ToolReview.effective_arguments`. This SDK
preview includes Python parameter names, defaults and type conversions.

- A dictionary, including `{}`, is a fresh copy. Editing it cannot
  change the tool call.
- `None` means the SDK could not safely preview the call. This includes
  hosted tools, `Agent` subclasses, dynamic tool catalogs, callable
  `is_enabled` checks and functions with custom validators.
  If a value matters for authorization, decline the request or obtain
  independent validation. Never guess a missing default.

Keep both fields private. Tool schemas can reach the model, so keep
credentials in your application context instead of parameter defaults.

Two hosted MCP servers can offer the same tool. Use
`ToolReview.mcp_server_label` together with the agent and tool names to
select an approved description. This field is `None` for other calls.
Keep raw labels private.

Supply a synchronous formatter that describes the action in plain text.
This example assumes an agent named `Assistant` with a tool named `label`.
The tool accepts one parameter, `value`. The formatter requires a
preview and rejects unexpected parameters, tools and values.

```python
from turnspan.turns import ToolReview


def describe_label(call: ToolReview) -> str:
    if (
        call.agent_name != "Assistant"
        or call.tool_name != "label"
        or call.tool_namespace is not None
        or call.mcp_server_label is not None
        or call.effective_arguments is None
        or call.effective_arguments.keys() != {"value"}
    ):
        raise ValueError("Unknown action")
    value = call.effective_arguments["value"]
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

## Record decisions and resume

Collect one boolean per review ID. Keep each decision with its ID even if
your UI reorders the rows. Separate calls can share a tool name or provider
call ID. The two methods use different turn IDs.

| Method | Turn ID | Result |
| --- | --- | --- |
| `server.approve` | Waiting turn | An `ApprovalReceipt` with the new turn's ID and state |
| `server.continue_approval` | New turn from the receipt | A stream that resumes the run on first read |

Open the stream while the new turn is `ACCEPTED`. Repeating the same
decisions returns the same turn and its current state. Different decisions
raise `ConflictError`. In your endpoint, map invalid decisions, conflicts
and missing resources to safe responses. The example handles a race where
another reader starts the turn after the receipt was returned.

```python
from fastapi import Response
from fastapi.responses import JSONResponse

from turnspan.errors import ConflictError
from turnspan.fastapi import ChatKitStreamingResponse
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

## Avoid repeating a hosted tool request

An approval receipt prevents a repeated decision from starting a second
turn. A single turn can still involve multiple HTTP attempts. The
[Agents SDK retry policy](https://github.com/openai/openai-agents-python/pull/6663)
disables automatic OpenAI client retries for requests with a hosted MCP
tool or approval response.

If the tool can change data and repeating it would be unsafe, pass an
`AsyncOpenAI(max_retries=0)` client to `OpenAIResponsesModel` for that agent.
Leave model retries disabled too. After a lost response, check the remote
service for a receipt before trying again. A failed turn alone cannot tell
you whether the service acted.

## Recover after a restart

Give handoff destinations from the same agent distinct agent names.
Two routes named `select_left` and `select_right` can reach different agents
both named `Desk`. The SDK can make the transfer, but Turnspan cannot
verify which desk owns a pending function by name. The turn fails before
publishing a review, even when handoff input guardrails are off.
Use names such as `Left desk` and `Right desk` and keep them stable across
workers. For custom routing, declare the destinations in `Handoff.target_agents`.

Turnspan verifies saved input results before it shows a review, accepts a
new decision or opens a continuation. It checks again when execution starts.
If a required result is missing or the policy no longer matches, handle
`ApprovalError` from `turnspan.errors`. Show a safe explanation, check any
actions already taken and obtain fresh validation before requesting another
decision. Keep private tool arguments and checkpoint data out of responses.
Records without an input policy binding cannot be resumed.
[Upgrade from Turnspan 18](../migrations/18-to-19.md)

### The effective arguments changed

Turnspan saves a private digest of the available previews with the review
IDs. It checks the values before showing summaries, accepting an approval
and resuming execution. If a value changes or its preview becomes
unavailable, Turnspan raises `ApprovalError` at `verify_checkpoint`.
Restore the original tool definitions and retry with the same IDs.
Changing defaults or converters can affect the review even when the
submitted text stays the same.

Before upgrading to Turnspan 23, finish pending local function reviews and
accepted continuations on the original workers. Older checkpoints cannot
verify a newly available preview. If the earlier workers are unavailable,
check prior effects before requesting fresh authorization. Keep the
complete checkpoint, including `argument_binding`, in custom stores.

### A worker no longer has a pending tool

For local functions, Turnspan checks the registration on the agent that
paused. A tool with the same name in another namespace or on another agent
cannot substitute for it. A missing, disabled or ambiguous registration
raises `ApprovalError` before formatting summaries, accepting a new approval
or starting its stream. The diagnostic stage is `verify_checkpoint`.

- If the [current wait](execution.md#choose-the-next-step) is `APPROVAL`,
  restore the original tool and request the summaries again. An older
  `WAITING` record may already have a successor.
- If the successor is `ACCEPTED`, restore the tool and call
  `continue_approval` with the same successor ID. Check the saved state
  first if another worker could have started it.
- If you already have the review IDs, you can reject all calls without
  the missing local function. A batch that approves any call requires
  all its pending local registrations. Completed calls are excluded.

For a custom `Handoff`, list every possible destination in `target_agents`.
Give destinations unique names and preserve them across restarts, including
inside agents used as tools. Turnspan checks the saved route without
running the routing callback again.

The SDK resolves local MCP tools, custom function inventories and callable
enablement rules at runtime. A matching name does not prove the implementation
is unchanged. Keep the original tool behavior available until outstanding
reviews have finished.

### A hosted MCP destination changed

Register each `HostedMCPTool` directly on the agent that requests approval.
Give it a unique server label on that agent and exactly one destination
(`server_url` or `tunnel_id` for new integrations). Only use a legacy
`connector_id` on a model that still supports it. See the
[OpenAI MCP guide](https://developers.openai.com/api/docs/guides/tools-connectors-mcp).
Turnspan cannot verify a hosted approval through a custom `get_all_tools`
implementation.

Turnspan includes the label, destination and approval mode in the private
checkpoint digest. Keep the same manual or callback mode for each server.
A manual decision can delay an automatic `on_approval_request` callback in
the same response. Turnspan checks that destination too, even though the
callback has no separate review ID. Completed calls need no registration.

The destination must match even when rejecting a request because the SDK
still needs to send the decision. You can rotate credentials and headers.
Your app must preserve the authorized account, permissions and callback
behavior.

If the registration changes, Turnspan raises `ApprovalError` at
`verify_checkpoint`. Restore the original registration and retry the
waiting review or accepted continuation with the same IDs.

Before upgrading to Turnspan 22, finish outstanding hosted approvals on
the original workers, including accepted continuations. Earlier checkpoints
cannot prove which destination was authorized. If the original workers
are unavailable, verify any external effects before requesting fresh
authorization. Never edit a checkpoint to bypass verification.

### Recover a lost receipt

If the response was lost, submit the same decisions for the original
waiting turn to recover the receipt. If the new turn already started,
[verify its outcome](troubleshoot.md#decide-whether-to-repeat-an-action)
before repeating any external action.

The server restores native SDK run state and the original delivery mode. Reopen
with the same tool definitions, model policy and authorized store after a
restart. Keep checkpoints private. Before upgrading workers, finish or expire
pending runs that use an incompatible format. [Agents SDK versioning](https://openai.github.io/openai-agents-python/human_in_the_loop/#versioning-pending-tasks)
