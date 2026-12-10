# FastAPI adapter

## Request handlers

Install the `fastapi` extra to use the packaged HTTP adapter. Pass the raw
FastAPI request and your authenticated context to `process_request`. Use
`process_operation` if the app parses the request first to authorize the
specific operation. The adapter returns JSON or a streamed response and
closes the stream on disconnect.

::: turnspan.fastapi
