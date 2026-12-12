# Entities

An entity is an object in your app, such as a document, article, or product.
The same object can appear in a user's message and an assistant's citation.
The direction determines which code you need.

## Entity sources for assistant messages

Return an annotation with an
[`EntitySource`](../api/turnspan/models.md#entities) from a response converter.
Set `interactive=True` to let the frontend handle clicks and preview requests.
The browser receives the entity's `data` field. Include only information the
viewer can read. See [Annotating with custom entities](../guides/add-annotations.md#annotating-with-custom-entities).

## Entity tags in user messages

The composer sends a selected [entity](https://openai.github.io/chatkit-js/api/openai/chatkit-react/type-aliases/entity/)
as [`UserMessageTagContent`](../api/turnspan/models.md#entities). Implement
`InputConverter.tag_to_message_content` to resolve the ID under the current
caller's permissions. Turnspan preserves each mention in the text and resolves
each distinct ID once per message conversion.
See [Accept rich user input](../guides/accept-rich-user-input.md#-mentions-tag-entities-in-user-messages).
