# Handle HTTP requests and streams

Start with the [agent, store and `RequestContext`](respond-to-user-message.md).
Choose one route for `/chatkit`. The examples below assume your app has
already initialized `server` with those objects.

| What the route needs | What to call |
| --- | --- |
| Authenticate, then let Turnspan read the body and send the response | [`process_request`](#authenticate-your-chatkit-endpoint) |
| Inspect a command or limit the body before dispatch | [`read_request` and `process_operation`](#apply-app-request-policy-before-processing) |
| Control the HTTP response and stream lifetime | [`Server.process`](#own-custom-http-delivery) |
| Run a typed Python operation directly | [`Server.execute`](../api/turnspan/server.md#operations) |

## Authenticate your ChatKit endpoint

The app owns authentication. This example requires middleware that sets
`request.user` and provides a stable `identity` for each authenticated user.
For a multi-tenant service, choose an owner ID unique across tenants.
Pass that identity to the store and tools through the request context.

```python
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response

from turnspan.fastapi import chatkit_openapi, process_request


def get_current_user_id(request: Request) -> str:
    if not request.user.is_authenticated:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return request.user.identity


app = FastAPI()
type UserId = Annotated[str, Depends(get_current_user_id)]


@app.post("/chatkit", openapi_extra=chatkit_openapi())
async def chatkit_endpoint(request: Request, user_id: UserId) -> Response:
    return await process_request(server, request, RequestContext(user_id=user_id))
```

Install the authentication middleware on this `app` before serving requests.
The [FastAPI adapter](../api/turnspan/fastapi.md) translates request errors
into HTTP responses and closes active streams on disconnect. It adds
`X-Request-ID` to its own responses. The app handles failures in middleware
and dependencies, including the 401 above.

Use [`on_request_finished`](../api/turnspan/diagnostics.md#interpret-completion)
to track delivery. An immediate response is recorded when prepared. Streaming
requests finish after the adapter sends or closes the stream. A disconnect
can happen after the reply was saved.

## Bound stalled stream writes

A slow connection can stop accepting writes without reporting a disconnect.
Turnspan gives the HTTP server 30 seconds to accept **each** stream write,
including headers and the final empty body. Time between events, model
latency and ordinary JSON replies are outside this limit.

Set `send_timeout_seconds` on `process_request`, `process_operation` or
`ChatKitStreamingResponse` to change the limit. Use a positive `int` or
`float` in seconds up to `threading.TIMEOUT_MAX`. Zero and `None` are
invalid. The request handlers reject invalid limits before starting work.
For example, an authenticated endpoint can allow ten seconds per write.

```python
async def respond(request: Request, context: RequestContext) -> Response:
    return await process_request(server, request, context, send_timeout_seconds=10)
```

If the deadline expires, Turnspan cancels the blocked send, closes the
stream and raises `TimeoutError`. This happens when the ASGI server runs
the response, after the route returns it. A timeout cannot tell you
whether the client disconnected. Check the [delivery and saved state](../api/turnspan/diagnostics.md#interpret-completion)
before retrying. A reply can be complete even when the closing write failed.

## Describe the endpoint in OpenAPI

A ChatKit endpoint takes a raw `Request` so the adapter can limit the body
as it arrives. FastAPI cannot infer the operation or the response format
from that signature. Add `openapi_extra=chatkit_openapi()` to the POST
route to document each operation’s parameters, status codes and `X-Request-ID`.
Add authentication and app-specific errors on the route.

With [live input](respond-to-user-message.md#correct-a-running-agent)
enabled, new streams also return `X-Turnspan-Thread-ID` and
`X-Turnspan-Turn-ID`. Expose these headers to cross-origin clients and
percent-decode each value once. A replay omits them. Send corrections
to a separate authenticated app endpoint.

In the [local demo](../quickstart.md), open `/docs` and inspect `POST /chatkit`.
The `threads.list` example returns a JSON page. A `threads.create` request
returns `text/event-stream`. After a stream starts, watch for an error event
even if the HTTP status is 200.

Choose an operation by its `type` and response format in the request schema.
For example, `threads.create` needs `params.input`, while `threads.list`
accepts an empty `params` object. The schema comes from the same Pydantic
models as the request parser. Route permissions, body limits and state
checks still apply at runtime.

The adapter sends `Cache-Control: no-store` on replies and errors. For a
stream it also sends `X-Accel-Buffering: no` to request immediate delivery
from proxies that honor it. Check time to first event through your own proxy.

## Apply app request policy before processing

Replace the route above if the app needs to inspect a command first. Use
`read_request` to enforce the same 34 MB ceiling as `process_request`. Set
`max_bytes` for a lower limit. This example allows 2 MB and expects your
`authorize_operation` function to raise an HTTP exception for disallowed
operations.

```python
from turnspan.errors import InvalidRequestError
from turnspan.fastapi import invalid_request_response, process_operation, read_request
from turnspan.protocol import to_operation


@app.post("/chatkit")
async def chatkit_endpoint(request: Request, user_id: UserId) -> Response:
    context = RequestContext(user_id=user_id)
    try:
        parsed = await read_request(request, max_bytes=2_000_000)
    except InvalidRequestError as error:
        return invalid_request_response(error)

    await authorize_operation(to_operation(parsed), context)
    return await process_operation(server, parsed, context)
```

`to_operation` exposes the typed Python command for your policy check.
Pass the original parsed ChatKit request to `process_operation`. Continue
checking access in the store, file service and tools when they read or
modify data.

This route handles parsing and policy checks before `process_operation`
starts. Count rejections from those steps in your app. Calling
`invalid_request_response` alone creates a response with a reference but
has no server callbacks to notify.

## Own custom HTTP delivery

For routine monitoring, register a [diagnostic observer](troubleshoot.md#connect-an-application-observer).
If you need to inspect the actual stream, use `Server.process` with an
authorized ChatKit request. This bypasses the adapter's HTTP error handling
and its headers for immediate responses. Your app must map exceptions, set
any correlation headers it needs and encode immediate replies.

To observe or buffer typed events while keeping Turnspan's SSE framing and
disconnect cleanup, subclass `ChatKitStreamingResponse`, override
`stream_events(self, result)`, and return your subclass instance from the
route when the server returns a `StreamingResult`. This example calls an
app-supplied `observe_event` function for each event. Keep it quick and
handle its own errors. An exception here can interrupt delivery. Avoid
logging raw events because they may contain conversation data.

```python
from collections.abc import AsyncIterator

from fastapi import Response

from turnspan.events import ThreadStreamEvent
from turnspan.fastapi import ChatKitStreamingResponse
from turnspan.protocol import encode_message
from turnspan.requests import ChatKitReq
from turnspan.server import StreamingResult


class ObservedResponse(ChatKitStreamingResponse):
    async def stream_events(
        self, result: StreamingResult
    ) -> AsyncIterator[ThreadStreamEvent]:
        async for event in super().stream_events(result):
            observe_event(event)
            yield event


async def custom_response(
    parsed_request: ChatKitReq, context: RequestContext
) -> Response:
    result = await server.process(parsed_request, context)
    if isinstance(result, StreamingResult):
        try:
            return ObservedResponse(result)
        except BaseException:
            await result.aclose()
            raise
    return Response(content=encode_message(result), media_type="application/json")
```

Call `await custom_response(parsed, context)` after the policy check in
place of `process_operation`. When the response runs, it closes both the
event iterator and the result. Close the result yourself if the endpoint
exits before handing it to the response.

If you implement the HTTP response yourself, consume the stream inside
`async with result` and encode each event with `encode_sse`. Before closing
from another task, cancel and await the active reader. Turnspan lets a
pending SDK read finish cleanup after cancelling the run. Bound the time
your own resource cleanup callbacks spend waiting on external services.
Protect pending store writes from cancellation. Read `result.final_state`
after [closing the stream](../concepts/thread-stream-events.md#closing-a-stream).
If the store outcome is unknown, [verify it before retrying](troubleshoot.md).
