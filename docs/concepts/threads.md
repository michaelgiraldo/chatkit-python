# Threads and items

In ChatKit, a **thread** represents a single conversation. It is the unit that ties together everything that happens in that conversation: messages, widgets, actions, system signals, and metadata. A thread is stored as an ordered history of **thread items**, which ChatKit loads, paginates, and renders as needed.

## What is a thread?

A thread is an ordered timeline that contains:

- Conversation history (user and assistant messages)
- Structured content such as widgets and workflows
- Internal signals that guide processing or model behavior
- Metadata like titles or status flags

Your thread store persists the conversation. Your application decides whether
visitors can update a thread or continue it.

## What are thread items?

Thread items are the individual records that make up a thread. Each item represents one meaningful unit in the conversation history, such as:

- A user message
- An assistant response
- A widget rendered by the assistant
- An app-owned record excluded from browser history

ChatKit maintains the order of items, streams new ones as they are produced, and paginates them when history is loaded.

## How threads are created and updated

A typical thread lifecycle looks like this:

- **Thread creation**. On the first user message, ChatKit calls `store.begin_turn`
  with the new thread and message. The store saves them together when it accepts
  the turn.
- **Appending items**. ChatKit persists completed thread items as the server
  streams them. Transient updates can reach the browser while an item is still
  in progress.
- **Updating metadata**. Apply a [`ThreadPatch`](../api/turnspan/store.md#turnspan.store.ThreadPatch) to the saved thread. In a streaming widget action, yield `await server.update_thread(turn, {"title": "New title"})` to save the change and update the browser. Use `store.patch_thread` when the change needs no stream event.
- **Loading history**: When history is enabled client-side, ChatKit retrieves past threads and their items. Users can continue an existing thread by default.
- **Closing or locking**. Set the thread status to `closed` or `locked` to update the client's input UI. Enforce any write restrictions in your server. Delete a thread when it should be removed from history.


## How thread items are used

Thread items serve two primary purposes in ChatKit:

### Model input

The browser reloads visible thread items. The agent continues from [private model history](model-memory.md).

See [Respond to a user message](../guides/respond-to-user-message.md) for a full walkthrough.

### UI rendering

On the client, ChatKit.js renders items incrementally as they stream in for the active thread. When a past thread is loaded, the same persisted items are re-rendered to reconstruct the conversation UI.

## Core item types

### User messages

[`UserMessageItem`](../api/turnspan/models.md#turnspan.models.UserMessageItem)s represent end-user input. They may include:

- Plain text entered by the user
- Optional `quoted_text` for reply-style UIs
- Attachment metadata


User text is not Markdown-rendered, but it may contain [@-mentions](../guides/accept-rich-user-input.md#-mentions-tag-entities-in-user-messages) if your integration enables them.


### Assistant messages

[`AssistantMessageItem`](../api/turnspan/models.md#turnspan.models.AssistantMessageItem) holds assistant text and [inline annotations](../guides/add-annotations.md). Widgets, client tool calls, and structured inputs are separate thread items.

Assistant text supports rich Markdown and is rendered progressively as it streams.

#### Markdown support

Assistant messages support:

- GitHub-flavored Markdown (headings, lists, code blocks, links, blockquotes)
- Stable list rendering during streaming (Safari-safe, no reflow)
- Optional single-newline line breaks
- Syntax-highlighted, copyable code blocks
- LaTeX math (inline and block)
- Tables with automatic sizing and horizontal scrolling
- Inline annotations that create interactive affordances in the UI

### Hidden context items

Hidden context items stay on the server. They are separate from native model history. Return a function result or use the agent's request-scoped instructions to provide facts to the model.

Use [`HiddenContextItem`](../api/turnspan/models.md#turnspan.models.HiddenContextItem) for an app's private record of an action or selection. Turnspan reserves [`SDKHiddenContextItem`](../api/turnspan/models.md#turnspan.models.SDKHiddenContextItem) for internal records. Both are excluded from browser pagination.

## Thread item actions

Thread item actions are quick action buttons associated with an assistant turn. They let users act on the output—such as retrying a response, copying content, or submitting feedback.

Actions are configured client-side using the [threadItemActions option](https://openai.github.io/chatkit-js/api/openai/chatkit-react/type-aliases/threaditemactionsoption/).

## Converting new input

[`InputConverter`](../api/turnspan/agent_input.md#turnspan.agent_input.InputConverter) converts the current user message or submitted form into native agent input. Supply a factory to the server when your app needs to resolve tagged entities or verified attachments using the caller's permissions. A retry converts the selected message again and restores its original predecessor. For subsequent turns, Turnspan reads prior native exchanges from [model memory](model-memory.md).

## Related guides
- [Respond to a user message](../guides/respond-to-user-message.md)
- [Pass extra app context to your model](../guides/pass-extra-app-context-to-your-model.md)
- [Add annotations in assistant messages](../guides/add-annotations.md)
- [Accept rich user input](../guides/accept-rich-user-input.md#-mentions-tag-entities-in-user-messages)
- [Handle feedback](../guides/handle-feedback.md)
- [Let users browse past threads](../guides/browse-past-threads.md)
