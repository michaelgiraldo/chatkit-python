# Tools

An agent can call a tool to get information or take an action. Choose where
to run it according to who can access the data and whether the model needs
the result.

| Task | Use | What happens next |
| --- | --- | --- |
| Look up an order in your database | Server tool | The SDK can use the result in the same run. |
| Read the current selection in a document | Client tool | The browser sends the result to a new turn. |
| Open a dialog without waiting for a result | [Client effect](../guides/update-client-during-response.md#trigger-client-side-effects-without-blocking) | The browser handles the event while the run continues. |

## Server tools

Register a Python function tool on your Agents SDK agent. Check access using
the authenticated request context in [`AgentContext`](../api/turnspan/agents.md#agent-context).
Turnspan saves the completed exchange, including private tool calls and
results, in [model history](model-memory.md). With streaming delivery, a
tool can also send progress or widgets to the browser.

If a tool requires human authorization, [pause for tool approval](../guides/tool-approvals.md)
before execution. Reviewing the final answer cannot undo an external action.
For tools that change data, [track the write](../guides/execution.md#track-external-writes)
so a lost reply does not lead to a second booking or payment.

## Client tools

Use streaming delivery for callbacks. A run can request one browser tool
and can also execute server tools. A run waiting for human approval cannot
also hand off a browser tool.

1. Configure the agent's `StopAtTools` with the Python tool name. In the
   tool, call `ctx.context.request_client_tool(ctx, name=..., arguments=...)`.
2. Turnspan uses a `ClientToolThreadStore` to save the pending
   `ClientToolCallItem` and its private invocation together, then streams
   the browser item.
3. ChatKit calls your `onClientTool` handler with the tool name and
   `params: {item_id, input}`. Return `{item_id, output}` with the same ID.
4. The server claims that pending call in the authorized thread. It saves
   the output and continues the agent with the result matched to the
   original model call, including the other tool results from that exchange.

After a lost response, resending the same item ID and JSON output uses the
original continuation. Different output conflicts. When the store accepts a
new message or retry, it cancels a still-pending call and rejects its late
callback.

[Client tool example](../guides/update-client-during-response.md#call-client-tools-mid-inference)
· [Callback lifecycle](../guides/update-client-during-response.md#know-when-a-callback-can-complete)
