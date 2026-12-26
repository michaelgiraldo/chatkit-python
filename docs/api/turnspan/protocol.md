# ChatKit protocol

For a custom transport, limit the body size as you read it. Validate the
[browser request](requests.md) with `request = parse_request(body)`.
Authorize the operation in your app before calling
`await server.process(request, context)`. Turnspan uses `to_operation`
to translate the request into a [typed operation](operations.md).

Send an immediate reply with `encode_message`. For a
[streaming result](server.md#streaming-results), call `encode_sse` on each
event and close the stream on disconnect. These encoders apply Turnspan's
browser visibility rules. See [custom HTTP delivery](../../guides/http-delivery.md#own-custom-http-delivery).

::: turnspan.protocol
