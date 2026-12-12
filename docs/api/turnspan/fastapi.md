# FastAPI adapter

## Request handlers

Install the `fastapi` extra to use the packaged HTTP adapter. Pass the raw
FastAPI request and your authenticated context to `process_request`. Use
`process_operation` if the app parses the request first to authorize the
specific operation. The adapter returns JSON or a streamed response and
closes the stream on disconnect.

Responses include a server-generated `X-Request-ID` header. Malformed JSON
returns HTTP 400. Inaccessible resources, conflicts and invalid operations
return HTTP 404, 409 and 422 respectively. Unexpected operation failures
before streaming return a generic HTTP 500 with a reference. Application
middleware and authentication run outside this adapter.

Once HTTP headers have been sent, check the stream for an error event.
A failed start or finish can produce a recovery message while the connection
is writable. A broken connection or a failed encoder can interrupt delivery.
[Investigate a failure](../../guides/troubleshoot.md)

::: turnspan.fastapi
