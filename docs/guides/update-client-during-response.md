# Update the client during a response

These agent tool examples use `delivery="streaming"`. Choose the interaction
based on whether the agent needs an answer from the browser.

| Goal | Tool API | What survives a reload |
| --- | --- | --- |
| [Show progress](#show-progress-while-tools-run) | `emit(ProgressUpdateEvent(...))` | No thread item |
| [Trigger a UI effect](#trigger-client-side-effects-without-blocking) | `emit(ClientEffectEvent(...))` | No thread item |
| [Ask the browser for data](#call-client-tools-mid-inference) | `request_client_tool(...)` | The saved call and its private continuation |

## Show progress while tools run

Inside a tool, use `AgentContext.emit` to enqueue a `ProgressUpdateEvent`.
The server forwards these updates alongside the reply.

```python
from agents import RunContextWrapper, function_tool
from turnspan.agents import AgentContext
from turnspan.events import ProgressUpdateEvent


@function_tool()
async def ingest_files(ctx: RunContextWrapper[AgentContext], paths: list[str]):
    await ctx.context.emit(ProgressUpdateEvent(icon="document", text="Uploading..."))
    await upload(paths)

    await ctx.context.emit(
        ProgressUpdateEvent(icon="search", text="Indexing and chunking...")
    )
    await index_files(paths)

    await ctx.context.emit(ProgressUpdateEvent(icon="check", text="Done"))
```

Use short, action-oriented messages. Publish updates when a user can observe a meaningful step.

### Buffer workflow events

A provider can stream a reasoning summary as a workflow. The first task
arrives in pieces. Replace the task at `task_index` on each update, even
when another task has identical text. Later summaries arrive complete.
If you buffer events, the initial workflow and earlier task updates keep
the values they had when emitted.

## Trigger client-side effects without blocking

Use `ClientEffectEvent` to ask the frontend to refresh a view, open a dialog,
or show a notification. The model keeps running without waiting for a result.

### Stream a client effect from your server

From an agent tool, publish an effect with `AgentContext.emit`. Pass JSON
values in `data`, including string-keyed objects, lists, and finite numbers.
Convert dates and UUIDs to strings and use `model_dump(mode="json")` for
Pydantic models before constructing the event.

```python
from agents import RunContextWrapper, function_tool
from turnspan.agents import AgentContext
from turnspan.events import ClientEffectEvent


@function_tool()
async def highlight_text(ctx: RunContextWrapper[AgentContext], index: int, length: int):
    await ctx.context.emit(
        ClientEffectEvent(
            name="highlight_text",
            data={"index": index, "length": length},
        )
    )
```

### Handle the client effect in ChatKit.js

Register `onEffect` with React's `useChatKit`, or listen for `chatkit.effect`
on the web component. [React hook reference](https://openai.github.io/chatkit-js/quick-reference/use-chatkit/)

```ts
const chatkit = useChatKit({
  // ...
  onEffect: ({name, data}) => {
    if (
      name === "highlight_text" &&
      typeof data?.index === "number" &&
      typeof data.length === "number"
    ) {
      highlightArticleText({index: data.index, length: data.length});
    }
  },
});
```

## Call client tools mid-inference

Client tool calls let the agent invoke browser or app callbacks
while preparing an answer. Register the tool on the client and server. The
Agents SDK ends its current run at the tool. ChatKit sends the request to the
browser, and Turnspan continues the agent with the returned result.
Use a `ClientToolThreadStore` to persist the callback and its invocation.
[Store requirements](custom-store.md#implement-the-client-tool-lifecycle)

### Define a client tool in your agent

Annotate the tool with the Agents SDK's `ToolContext` and call
`ctx.context.request_client_tool(ctx, ...)` to tie the browser callback to
the model invocation. Include the client tool in `stop_at_tool_names`. The
example uses your application's `my_project` helper to supply the project ID.
`StopAtTools` ends the current run after tool execution. It can execute server
tools from the same response, and Turnspan preserves their outputs for
continuation. Turnspan accepts one browser tool invocation per run.

Turnspan retains the native input and tool results locally by default. The
browser handler name and parameters can differ from the model function name
and arguments.
[Agents SDK tool use](https://openai.github.io/openai-agents-python/agents/#tool-use-behavior)

```python
from agents import Agent, StopAtTools, function_tool
from agents.tool_context import ToolContext
from turnspan.agents import AgentContext


@function_tool(description_override="Read the user's current canvas selection.")
async def get_selected_canvas_nodes(ctx: ToolContext[AgentContext]) -> None:
    ctx.context.request_client_tool(
        ctx,
        name="get_selected_canvas_nodes",
        arguments={"project": my_project()},
    )


assistant = Agent[AgentContext](
    name="Canvas assistant",
    model="gpt-6.2-sol",
    tools=[get_selected_canvas_nodes],
    tool_use_behavior=StopAtTools(stop_at_tool_names=[get_selected_canvas_nodes.name]),
)
```

### Register the client tool in ChatKit.js

Register an `onClientTool` callback that handles the name passed to
`request_client_tool`. Turnspan supplies the saved item ID and the tool
arguments as `params.item_id` and `params.input`. Return the same item ID
with your tool's JSON output. The canvas tool below takes a project ID
under `input.project` and returns the selected nodes under `output.nodes`.
[ChatKit.js callback API](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/chatkitoptions/#onclienttool)

```ts
const chatkit = useChatKit({
  // ...
  onClientTool: async ({name, params}) => {
    const {item_id, input} = params;
    if (
      name !== "get_selected_canvas_nodes" ||
      typeof item_id !== "string" ||
      !item_id ||
      typeof input !== "object" ||
      input === null ||
      !("project" in input) ||
      typeof input.project !== "string"
    ) {
      throw new Error("Unexpected client tool request");
    }

    const nodes = myCanvas.getSelectedNodes(input.project);
    return {
      item_id,
      output: {nodes: nodes.map((node) => ({id: node.id, kind: node.type}))},
    };
  },
});
```

### Stream and resume

Configure the native agent on the server with `Server(assistant, store=store)`.
The runtime saves the pending browser item and its private invocation together
before publishing the item to ChatKit.

ChatKit.js posts the callback's return value as `params.result` in the
existing `threads.add_client_tool_output` operation.

```json
{
  "type": "threads.add_client_tool_output",
  "params": {
    "thread_id": "thr_example",
    "result": {
      "item_id": "tc_example",
      "output": {"nodes": [{"id": "node_1", "kind": "text"}]}
    }
  }
}
```

The Python request model exposes that result as
[`ClientToolCallbackResult`](../api/turnspan/operations.md).
The server uses the authenticated request context, the thread ID, and the
item ID to find the invocation. It commits the result and its successor turn
in one transaction. Only the request that wins the start of that turn runs the
agent. Keep the provider call ID and native continuation in the authorized store.

| Identifier | Purpose |
| --- | --- |
| Browser `item_id` | Identifies the exact transcript item the browser is answering. |
| Turnspan `turn.id` | Identifies one [attempt](execution.md#find-the-right-attempt) within an execution. |
| Provider `invocation.call_id` | Associates a function output with its model tool call. |

Give each independent function call a distinct `call_id`. If a follow-up
forgets an earlier result, [check the provider and gateway](../concepts/model-memory.md#keep-tool-results-distinct)
before changing the browser callback.

The browser item carries its name, arguments, status, and output. Send only
display-safe arguments. Treat callback output as untrusted input, including
when it names a resource that another tool will access.

### Build the next model request

Choose [`memory`](../concepts/model-memory.md) for new messages and
`client_tool_continuation` for the browser's answer. Both default to
`"local"`. The last column shows what Turnspan sends when the browser replies.

| `memory` | `client_tool_continuation` | New message with a saved parent | Browser reply |
| --- | --- | --- | --- |
| `local` | `local` | Local history and new input | Local history and the resumed exchange |
| `local` | `responses` | Local history and new input | Response ID and tool outputs |
| `responses` | `local` | Parent response ID and new input | Local history and the resumed exchange |
| `responses` | `responses` | Parent response ID and new input | Response ID and tool outputs |

For example, if a server lookup and a browser selection ran together, the
resumed exchange includes both results. With Responses continuation, Turnspan
sends just those outputs with the ID of the response that requested them.
The saved invocation determines how to resume, even if a new worker has a
different callback default. Keep a compatible model and storage policy until
pending Responses callbacks finish. An incompatible worker fails the turn
before calling the model.

Either `"responses"` setting enables provider storage and requires a compatible
Responses agent. Output guardrails require both settings to use local history.
Reviewed text delivery cannot issue or resume browser tools.

### Know when a callback can complete

Each thread can have one pending client tool call. A completed handoff leaves
that exact call pending so a callback can arrive later, even after the server
restarts with a durable store. An accepted new message, retry, or streaming
widget action supersedes the current turn and cancels a pending call.
Deleting the call cancels it, and deleting the thread invalidates every
callback for that thread. Closing or failing a stream before it finishes the
handoff cancels the exact call the stream opened if it is still pending.
A result that already won the atomic claim stays completed.

The server matches the item ID even if other items were written to the
transcript after the request. A missing or inaccessible item returns HTTP
404. A cancelled call or a second submission with a different result returns
HTTP 409. The store verifies the originating turn still owns the thread
when it accepts the first result.

Resend the same item ID and JSON output after a lost response. An authorized
repeat returns the existing continuation. The public stream emits reply events
only from the request that starts the turn. Reload the visible thread to see
the saved reply after another request has finished. Read the private
invocation's `continuation_turn_id`, then call
`await store.load_turn_state(thread_id, continuation_turn_id, context)`.
A structured form follows the same rules for its submitted answers. If the
result is uncertain, [check the saved turn and external effects](troubleshoot.md)
before repeating any action.

| What happened | What persisted |
| --- | --- |
| The result reached SQLite and the HTTP request closed before the stream was read. | The item is complete. The successor remains `ACCEPTED` and an identical submission can start it after restart. |
| Two requests tried to run the same accepted result. | The first start changes the successor to `RUNNING`. The other stream closes without emitting events or executing tools. |
| The server completed the reply before the client received it. | The successor is `COMPLETED` and the reply is available through normal thread history. |
| A worker stopped responding after starting an external action. | Its durable state can still be `RUNNING`. [Verify the worker and the action](execution.md#retire-a-lost-worker) before recovery. Repeating the callback will not start another execution. |

### Verify the browser tool

1. Send a message that requests the browser tool. Complete its callback
   after reopening the server with the same durable store.
2. Check that the browser receives its handler input and the next model run
   receives the tool results with the original `call_id` values. Use your
   application's selected continuation strategy.
3. Resubmit an identical result and verify that the agent starts only once.
   Change the result and verify that it conflicts. Check that a callback
   cancelled by a newer message also conflicts.
4. With the ChatKit web component, trigger the same tool twice in one
   thread. Check that it receives two different item IDs, submits each
   corresponding callback, and displays the final reply. Inspect SSE and
   reloaded history JSON for the display arguments and output. Use a
   distinct synthetic value in private model input and confirm it is
   absent from both browser payloads.
