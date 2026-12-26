# Agent tools and response conversion

## Agent context

An Agents SDK function tool receives a Turnspan `AgentContext` through its
run context. Read the authenticated caller from `ctx.context.request_context`.
Return the tool's result to the agent.

During streaming delivery, use `stream_widget` to send a widget and `emit`
to send progress or a client effect. Use [`request_client_tool`](../../concepts/tools.md#client-tools)
when the model needs a result from the browser. [Reviewed text](../../guides/respond-to-user-message.md#deliver-reviewed-text)
withholds intermediate output and disallows browser callbacks.

Use [`run_effect`](../../guides/execution.md#track-external-writes) to
reserve an external action before sending it. The app chooses a stable key
and passes the generated effect ID to the destination. Reconcile an uncertain
result before starting another action.

## Response conversion

Supply a `ResponseStreamConverter` to control how Turnspan displays provider
citations and generated images. For example, the converter can map a file
citation to an authorized download link or store generated image bytes and
return a URL.

::: turnspan.agents
