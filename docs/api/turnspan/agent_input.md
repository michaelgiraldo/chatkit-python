# Agent input

`InputConverter` maps messages and form answers to model input. Pass a factory
that takes the request context as the server’s `input_converter` argument.
Override `attachment_to_message_content` for [files](../../guides/upload-files.md#convert-attachments-to-model-input)
and `tag_to_message_content` for [tagged entities](../../guides/accept-rich-user-input.md#convert-tags-into-model-input-in-your-server).
The defaults raise `NotImplementedError` when those inputs appear.
Both hooks return one `ResponseUserInputContentParam` from
`openai.types.responses`. Choose a content type the configured model accepts.

Turnspan converts new messages after saving them. For retries it converts
the saved message again under the current caller's permissions before
changing the thread. Use [`prepare_user_message`](../../guides/respond-to-user-message.md#prepare-new-messages-before-saving-them)
to reject a new message before storage.

::: turnspan.agent_input
