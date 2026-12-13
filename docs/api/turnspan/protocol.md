# ChatKit protocol

For a custom transport, call `parse_request(body)` to validate the
[browser request](requests.md), authorize the operation in your app, then
call `await server.process(request, context)`. Turnspan uses `to_operation`
to translate the request into a [typed operation](operations.md).

Send an immediate reply with `encode_message`. For a
[streaming result](server.md#streaming-results), call `encode_sse` on each
event and close the stream on disconnect. These encoders apply Turnspan's
browser visibility rules. See [custom HTTP delivery](../../guides/http-delivery.md#own-custom-http-delivery).

::: turnspan.protocol
