# Pass extra app context to your model

Sometimes the model needs information that is not part of the thread: the current route, user plan, selected document, feature flags, or host-app state. This guide shows several patterns for passing that extra context into your inference pipeline.

At a high level:

- Send app/user context from the client to your ChatKit server on every request.
- Fetch context on demand with tools (including client tools).
- Provide trusted, request-specific guidance through the agent’s dynamic instructions.

## Send app context with each request

### Attach headers from `useChatKit`

Use a custom `fetch` (or equivalent) when configuring `useChatKit` to attach app/user context via headers to every request:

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

Sometimes you only need extra context for certain requests—fetch it on demand with tools instead of sending it for every turn.

### Server tools that fetch app context

Define a server tool that looks up app state (for example, the user’s current workspace or preferences) and returns a JSON payload to the model:

```python
from agents import RunContextWrapper, function_tool

from turnspan.agents import AgentContext


@function_tool(description_override="Fetch the user's workspace context.")
async def get_workspace_context(ctx: RunContextWrapper[AgentContext]):
    workspace = await load_workspace(ctx.context.request_context.org_id)
    return {
        "workspace_id": workspace.id,
        "features": workspace.feature_flags,
    }
```

Include this tool in your agent so the model can call it when it needs that information.

### Client tools for browser/app-only state

When the context only exists on the client (selection, viewport, local app state), use a client tool:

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

On the client, implement the callback:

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
