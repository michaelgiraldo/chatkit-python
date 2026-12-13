# Pass extra app context to your model

Turnspan passes your authenticated request context to the agent's tools.
The model sees only the values your app sends through instructions, tool
results, or converted model input.

| Information | Where to get it |
| --- | --- |
| Organization and membership | [Resolve the caller's session](#send-app-context-with-each-request) on the server |
| Workspace data | [Authorize a server lookup](#server-tools-that-fetch-app-context) when the model asks |
| Current selection | [Ask the browser](#client-tools-for-browserapp-only-state) through a client tool |

## Send app context with each request

### Attach headers from `useChatKit`

Use a custom `fetch` to send the selected organization as a request header.
The selection is a hint. The server checks membership on each request.

```tsx
const chatkit = useChatKit({
  api: {
    url: backendUrl,
    domainKey,
    fetch: (input, init) => {
      const request = new Request(input, init);
      request.headers.set("X-Org-Id", currentOrgId);
      return fetch(request);
    },
  },
});
```

Read the requested organization before calling `process_request`. Resolve
membership and plan from the authenticated application session, then pass those
verified values in your request context.

```python
from dataclasses import dataclass

from fastapi import Request, Response

from turnspan.fastapi import process_request


@dataclass
class RequestContext:
    user_id: str
    org_id: str
    plan: str


@app.post("/chatkit")
async def chatkit_endpoint(request: Request) -> Response:
    context = await resolve_request_context(request, request.headers.get("X-Org-Id"))
    return await process_request(server, request, context)
```

Implement `resolve_request_context` to authenticate the caller and check
membership in the requested organization. If each organization has its own
conversation history, set `context.user_id` to the authenticated membership ID
when using the [SQLite store](../api/turnspan/sqlite.md). The store scopes
threads by that field alone. Turnspan supplies the request context to tools
through `AgentContext`.

## Fetch context on demand with tools

### Server tools that fetch app context

A server tool can supply current workspace data to the model on demand.

```python
from agents import RunContextWrapper, function_tool

from turnspan.agents import AgentContext


@function_tool(description_override="Fetch the user's workspace context.")
async def get_workspace_context(ctx: RunContextWrapper[AgentContext]):
    workspace = await load_workspace(ctx.context.request_context)
    return {
        "workspace_id": workspace.id,
        "features": workspace.feature_flags,
    }
```

Implement `load_workspace` to check access for this caller and return only
model-safe workspace fields. Include the tool in your agent's tool list.

### Client tools for browser/app-only state

Use a client tool when only the browser knows the current selection.

```python
from agents import function_tool
from agents.tool_context import ToolContext
from turnspan.agents import AgentContext


@function_tool(description_override="Read the user's current canvas selection.")
async def get_canvas_selection(ctx: ToolContext[AgentContext]) -> None:
    ctx.context.request_client_tool(
        ctx,
        name="get_canvas_selection",
        arguments={},
    )
```

Return the saved item ID and selection from the browser callback.

```ts
const chatkit = useChatKit({
  // ...
  onClientTool: async ({name, params}) => {
    const {item_id} = params;
    if (name !== "get_canvas_selection" || typeof item_id !== "string" || !item_id) {
      throw new Error("Unexpected client tool request");
    }
    const selection = myCanvas.getSelection();
    return {
      item_id,
      output: {
        nodes: selection.map((node) => ({
          name: node.name,
          description: node.description,
        })),
      },
    };
  },
});
```

Configure the agent to [stop at the client tool](update-client-during-response.md#define-a-client-tool-in-your-agent).
Use a `ClientToolThreadStore` so the server can claim the callback atomically.
ChatKit sends the echoed item ID and result to the server, which resumes the recorded
invocation and retains the native tool result for subsequent questions.
[Browser tools](update-client-during-response.md#call-client-tools-mid-inference)

## Provide application context on each turn

Use an SDK agent with dynamic instructions when the model needs trusted
request-scoped guidance. Use an authorized function tool for changing data.
The server retains the tool call and its result privately after the exchange
completes. [Model memory](../concepts/model-memory.md)
