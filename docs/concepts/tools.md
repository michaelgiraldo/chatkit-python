# Tools

Tools let the assistant call into your application logic during a turn—for example to search data, run a workflow, or fetch the user’s current context—then feed the results back into the model.

At a high level:

- **Server tools** run on your backend. The inference pipeline returns their
  results to the model. A tool can also emit progress or widgets for the browser.
- **Client tools** run in the browser or host app. ChatKit surfaces the call as a streamed thread item. The tool’s output becomes input for a new agent run.

## Server tools

Register a Python function tool on your Agents SDK agent. The SDK runs it
and feeds its result back to the model. Turnspan projects the run's public
events into the ChatKit thread and saves the completed exchange in model
history.

Use server tools to:

- Look up data in your own APIs or databases.
- Kick off long-running jobs while streaming progress updates.
- Update your own domain state (tickets, orders, files, etc.) in response to a turn.

From the model’s perspective, tools are structured, named capabilities it can invoke instead of guessing from free text.

## Client tools

Some operations can only run on the client—for example:

- Reading the current selection in a canvas or document.
- Reading selected local application state your backend cannot access directly.
- Calling into the host app (for example, a design tool or IDE) via its own APIs.

Client tools let the model request that kind of data in a streamed response.

- On the server, you configure the Agents SDK to end the current run at the client tool with `StopAtTools`. Turnspan accepts one browser invocation per run and preserves the outputs of server tools executed in the same response.
- An agent tool calls `ctx.context.request_client_tool(...)`. Turnspan uses a
  `ClientToolThreadStore` to save the pending `ClientToolCallItem` and private
  invocation together, then streams the browser item.
- ChatKit calls your `onClientTool` handler with the tool name and
  `params: {item_id, input}`. Return `{item_id, output}` with the same item ID.
- The server claims the exact pending call in the authorized thread, saves the output, and resumes the agent with the result matched to the original native function call. Turnspan also restores any sibling tool results from that exchange.

A callback can start one continuation. Resending the same item ID and JSON
output after a lost response uses the original continuation. A different
output conflicts. When the visitor sends a new message or retries the turn,
the store cancels a still-pending call and rejects its late callback.
[Client tool lifecycle](../guides/update-client-during-response.md#know-when-a-callback-can-complete)

Use client tools when the model needs fresh, local context it cannot safely obtain from server-side state alone.

[Client tool example](../guides/update-client-during-response.md#call-client-tools-mid-inference)
