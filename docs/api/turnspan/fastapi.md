# FastAPI adapter

## Request handlers

Install the `fastapi` extra to use the packaged HTTP adapter. Pass the raw
FastAPI request and your authenticated context to `process_request`. Use
`process_operation` if the app [parses and authorizes the request](../../guides/http-delivery.md#apply-app-request-policy-before-processing)
first. Pass the `ChatKitReq` returned by `await read_request(request)`.
Typed Python operations go to [`Server.execute`](server.md#operations).
The adapter returns JSON or a streamed response and closes the stream on
disconnect. A [per-write timeout](../../guides/http-delivery.md#bound-stalled-stream-writes)
covers stream headers, each event and the final empty body.

`process_request` counts actual body bytes as it reads. It returns HTTP 413
above 34,000,000 bytes, including the JSON envelope. Set a smaller limit at
your proxy when appropriate. With `process_operation` the app reads the
body first. Use `read_request` to apply the same limit or set `max_bytes`
to a lower one. The reader raises an HTTP exception on overflow. A custom
transport that calls [`parse_request`](protocol.md) directly must bound the
body before parsing.

Use [`chatkit_openapi()`](../../guides/http-delivery.md#describe-the-endpoint-in-openapi)
as the route's `openapi_extra` to show operation-specific request fields, JSON replies and event streams.

Adapter responses carry `Cache-Control: no-store` and a server-generated
`X-Request-ID` header. When live input is enabled, the adapter also sends
[thread and turn IDs](../../guides/http-delivery.md#describe-the-endpoint-in-openapi)
on new streams.

Malformed JSON returns HTTP 400. Inaccessible resources, conflicts and invalid operations
return HTTP 404, 409 and 422 respectively. Unexpected operation failures
before streaming return a generic HTTP 500 with a reference. Application
middleware and authentication run outside this adapter.

Once HTTP headers have been sent, check the stream for an error event.
A failed start or finish can produce a recovery message while the connection
is writable. A broken connection or a failed encoder can interrupt delivery.
[Investigate a failure](../../guides/troubleshoot.md)

::: turnspan.fastapi
