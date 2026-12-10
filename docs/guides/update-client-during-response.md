# Update the client during a response

Keep your UI responsive while the server is working: stream progress text, trigger client-side effects, and run client tools mid-response without blocking everything else.

This guide covers three patterns:

- Progress updates for lightweight status while tools run
- Client effects for fire-and-forget UI behavior
- Client tools for round-trips to the browser/app during inference

## Show progress while tools run

Use `ProgressUpdateEvent` when you need lightweight, real-time status. These updates stream immediately to the client and disappear after the turn—they are not stored in the thread.

### From tools

Inside a tool, use `AgentContext.emit` to enqueue progress events. In streaming
mode, the server forwards them alongside the reply. Progress stays
out of the stored thread history.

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

## Trigger client-side effects without blocking

Send `ClientEffectEvent` to trigger fire-and-forget UI work (such as refreshing a view, opening a modal, or showing a toast) without creating thread items or pausing the model stream.

Client effects are ephemeral: they stream immediately to ChatKit.js, trigger your registered effect handler, and are not persisted to the thread history. Use client tool calls instead when you need a round-trip response from the client.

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
[Store requirements](respond-to-user-message.md#implement-the-client-tool-lifecycle)

Use client effects instead when you do not need to wait for the client callback response for the rest of your response.

### Define a client tool in your agent

Annotate the tool with the Agents SDK's `ToolContext` and call
`ctx.context.request_client_tool(ctx, ...)` to tie the browser callback to
the model invocation. Include the client tool in `stop_at_tool_names`. The
example uses your application's `my_project` helper to supply the project ID.
`StopAtTools` ends the current run after tool execution. It can execute server
tools from the same response, and Turnspan preserves their outputs for
continuation. Turnspan accepts one browser tool invocation per run.

By default, Turnspan retains the native input and tool results locally and uses them when the browser calls back. Set the server’s `client_tool_continuation` policy before running the agent. The browser handler name and parameters can differ from the
model function name and arguments.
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
[`ClientToolCallbackResult`](../api/turnspan/operations.md#turnspan.operations.ClientToolCallbackResult).
The server uses the authenticated request context, the thread ID, and the
item ID to find the invocation. It commits the result and its successor turn
in one transaction. Only the request that wins the start of that turn runs the
agent. Keep the provider call ID and native continuation in the authorized store.

| Identifier | Purpose |
| --- | --- |
| Browser `item_id` | Identifies the exact transcript item the browser is answering. |
| Turnspan `turn.id` | Identifies the server execution that owns writes for the thread. |
| Provider `invocation.call_id` | Associates a function output with its model tool call. |

The browser item carries its name, arguments, status, and output.
Only include fields suitable for the browser in the tool arguments.

### Build the next model request

With local history, Turnspan restores the native input at the exact browser
tool call, preserves sibling tool outputs, and inserts the browser result
with the matching provider call ID. The visible thread supplies the UI
history on reload.

For eligible Responses agents that use provider storage, configure
`client_tool_continuation="responses"` on the server. Turnspan enables response storage and sends the recorded response ID with the new tool output. This option controls browser callbacks. `memory="responses"` controls continuation for ordinary messages. Choose local history when using output guardrails. Reviewed text delivery cannot publish a browser tool request. [Model memory](../concepts/model-memory.md)

### Know when a callback can complete

Each thread can have one pending client tool call. A completed handoff leaves
that exact call pending so a callback can arrive later, even after the server
restarts with a durable store. New messages and retries cancel the pending
call. Deleting the call cancels it, and deleting the thread invalidates every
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
invocation's `continuation_turn_id` with `load_turn_state` to check its
durable status. A structured form follows the same rules for its submitted answers.

| What happened | What persisted |
| --- | --- |
| The result reached SQLite and the HTTP request closed before the stream was read. | The item is complete. The successor remains `ACCEPTED` and an identical submission can start it after restart. |
| Two requests tried to run the same accepted result. | The first start changes the successor to `RUNNING`. The other stream closes without emitting events or executing tools. |
| The server completed the reply before the client received it. | The successor is `COMPLETED` and the reply is available through normal thread history. |
| A worker stopped responding after starting an external action. | Its durable state can still be `RUNNING`. Inspect the action's outcome before attempting recovery. Repeating the callback will not start another execution. |

### Verify the browser tool

1. Send a message that requests the browser tool. Complete its callback
   after reopening the server with the same durable store.
2. Check that the browser receives its handler input and the next model run
   receives the tool results with the original `call_id` values. Use your
   application's selected continuation strategy.
3. Resubmit an identical result and verify that the agent starts only once.
   Change the result and verify that it conflicts. Check that a callback
   cancelled by a newer message also conflicts.
4. With the real ChatKit browser client, trigger the same tool twice in one
   thread. Check that it receives two different item IDs, submits each
   corresponding callback, and displays the final reply. Inspect SSE and
   reloaded history JSON for the display arguments and output. Use a
   distinct synthetic value in private model input and confirm it is
   absent from both browser payloads.


