# Agent tools and response conversion

## Agent context

An Agents SDK function tool receives a Turnspan `AgentContext` through its
run context. Use `stream_widget` to send a widget and `emit` to send progress
or a client effect during streaming delivery. Return the tool’s result to make
it available to the agent.

## Response conversion

Supply a `ResponseStreamConverter` to control how Turnspan displays provider
citations and generated images. For example, the converter can map a file
citation to an authorized download link or store generated image bytes and
return a URL.

::: turnspan.agents
