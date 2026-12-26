# Threads and items

A **thread** is one conversation. Its ID identifies the conversation across
browser requests, retries and server restarts.

## What is a thread?

The thread has metadata such as its title and status. The browser reads an
ordered transcript of messages, widgets and other thread items. Turnspan also
keeps private model history for the thread so the agent can use a tool result
that the browser never displayed. The store scopes both histories to the
authenticated caller. [Model memory](model-memory.md)

## What are thread items?

Each thread item records one part of a conversation. Examples include

- A user message
- An assistant response
- A widget rendered by the assistant
- An app-owned record excluded from browser history

Turnspan streams visible items as they are produced and reads saved items
from the store in pages. Both paths exclude private context items. Pages
default to 20 items. Use a positive integer for `threads.list` or
`items.list`. Larger requests return up to 100 records per page.
Follow the returned cursor while `has_more` is true. Pages
and retries follow the order in which the store accepted items. A message
with an earlier timestamp may appear later if its input checks took longer.

## How threads are created and updated

- **Thread creation**. On the first user message, Turnspan calls `store.begin_turn`
  with the new thread and message. The store saves them together when it accepts
  the turn.
- **Appending items**. Turnspan persists completed thread items as the server
  streams them. Transient updates can reach the browser while an item is still
  in progress.
- **Updating metadata**. Apply a [`ThreadPatch`](../api/turnspan/store.md#thread-storage)
  to the saved thread. In a streaming widget action, use
  `yield await server.update_thread(turn, {"title": "New title"})` to save
  the change and update the browser. Use `store.patch_thread` for a change
  that needs no stream event.
- **Loading history**. When history is enabled, ChatKit retrieves past
  threads and their items. Users can continue an existing thread.
- **Closing or locking**. Set the status to `ClosedStatus()` or
  `LockedStatus()` to disable the composer and [block new work](../guides/browse-past-threads.md#block-server-side-work-when-locked-or-closed).
  Both states keep the transcript readable.

## How thread items are used

ChatKit renders items as they stream and reads saved items when a visitor
reopens a thread. For a new model turn, Turnspan converts the incoming
message or form and loads its private model history. The number of items on
a browser history page has no bearing on the number of exchanges the agent
receives. [Respond to a user message](../guides/respond-to-user-message.md)

## Core item types

### User messages

[`UserMessageItem`](../api/turnspan/models.md#messages) represents end-user input and can include the following.

- Plain text entered by the user
- Optional `quoted_text` for reply-style UIs
- [File and image attachments](../guides/upload-files.md)

User text is not Markdown-rendered, but it may contain [@-mentions](../guides/accept-rich-user-input.md#-mentions-tag-entities-in-user-messages) if your integration enables them.

### Assistant messages

[`AssistantMessageItem`](../api/turnspan/models.md#messages) holds assistant text and [inline annotations](../guides/add-annotations.md). Widgets, client tool calls, and structured inputs are separate thread items.

Assistant text supports rich Markdown and is rendered progressively as it streams.

#### Markdown support

ChatKit can render the following in assistant messages.

- GitHub-flavored Markdown (headings, lists, code blocks, links, blockquotes)
- Optional single-newline line breaks
- Syntax-highlighted, copyable code blocks
- LaTeX math (inline and block)
- Tables with automatic sizing and horizontal scrolling
- Inline annotations that create interactive affordances in the UI

### Hidden context items

Hidden context items stay on the server, separate from native model history.
Return a function result or use the agent’s request-scoped instructions to
provide facts to the model.

Use [`HiddenContextItem`](../api/turnspan/models.md#private-items) for an
app’s private record of an action or selection. Turnspan reserves
`SDKHiddenContextItem` for internal records.

## Thread item actions

Thread item actions are quick action buttons associated with an assistant turn.
They let users act on the output—such as retrying a response, copying content,
or submitting feedback.

Actions are configured client-side using the [threadItemActions option](https://openai.github.io/chatkit-js/api/openai/chatkit-react/type-aliases/threaditemactionsoption/).

## Converting new input

[`InputConverter`](../api/turnspan/agent_input.md) converts the current user
message or submitted form into native agent input. Supply a factory to the
server to resolve tagged entities or verified attachments using the caller’s
permissions. A [retry](model-memory.md#retry-a-message) converts the
selected message again. The previous answer and later messages survive a
failed retry. A successful retry replaces both the later transcript and
its private model exchanges.

## Related guides

- [Respond to a user message](../guides/respond-to-user-message.md)
- [Pass extra app context to your model](../guides/pass-extra-app-context-to-your-model.md)
- [Add annotations in assistant messages](../guides/add-annotations.md)
- [Accept rich user input](../guides/accept-rich-user-input.md)
- [Handle feedback](../guides/handle-feedback.md)
- [Let users browse past threads](../guides/browse-past-threads.md)
