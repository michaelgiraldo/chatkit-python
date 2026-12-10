# Thread and item models

## Messages

`UserMessageItem` and `AssistantMessageItem` represent saved messages in a
thread. User messages can include text, tagged entities, and attachments.
Assistant messages carry the projected response content and its annotations.

## Widgets

A `WidgetItem` stores a widget tree in the transcript. Its item ID lets the
browser and server address the same widget when it changes.

## Structured input

A `StructuredInputItem` requests freeform or multiple-choice answers. The
server uses the resulting submission to continue the conversation.

## Entities

`UserMessageTagContent` represents an entity tagged by the visitor.
`EntitySource` represents an entity referenced by an assistant annotation.

## Private items

`HiddenContextItem` and `SDKHiddenContextItem` are server-side records.
Browser history excludes them. The agent’s replayable history is stored
separately as [model exchanges](memory.md).

::: turnspan.models
