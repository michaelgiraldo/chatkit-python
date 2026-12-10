# Attachments

## Attachment service

Pass an `AttachmentService` to `Server(attachments=...)` and use a conversation
store that implements `AttachmentRecordStore`. The packaged SQLite store
implements that contract. Your app supplies the file storage and serves the
bytes.

| Upload path | What your app supplies |
| --- | --- |
| [Direct upload](../../guides/accept-rich-user-input.md#direct-upload) | An endpoint that saves the bytes and calls `Server.register_uploaded_attachment` to verify the file and register it as ready. |
| [Two-phase upload](../../guides/accept-rich-user-input.md#two-phase-upload) | A `prepare_upload` callback that returns the upload target, and a file store that verifies the uploaded bytes before the message is accepted. |

## Binding to messages

Turnspan verifies that the upload is ready before accepting a message. Custom
stores can use `bind_attachment` to check and bind the verified record inside
the transaction that saves the message.

See [attachment access control](../../guides/accept-rich-user-input.md#enforce-attachment-access-control)
for ownership checks and serving files.

::: turnspan.attachments
