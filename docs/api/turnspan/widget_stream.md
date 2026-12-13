# Widget streaming

From an agent tool, use [`AgentContext.stream_widget`](agents.md#agent-context).
The lower-level `stream_widget` helper turns a single widget into a completion
event or an async generator of snapshots into an event stream.

`diff_widget` emits text deltas for append-only changes to `Text` or `Markdown`
components with unique, stable IDs. Other changes replace the root.
Identical snapshots produce no updates.

::: turnspan.widget_stream
