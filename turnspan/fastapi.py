"""HTTP responses for FastAPI apps using ChatKit."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine
from contextlib import aclosing, asynccontextmanager
from threading import TIMEOUT_MAX
from typing import Any, get_args
from urllib.parse import quote

from anyio import CancelScope
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from ._recovery import recovery_event, recovery_message
from ._request import RequestScope, current_request, request_scope
from ._stream import _close_after_error, _close_stream, _closing_stream
from ._tasks import settle_task
from .diagnostics import Delivery, Diagnostic, Outcome, Stage
from .errors import (
    ConflictError,
    InvalidOperationError,
    InvalidRequestError,
    NotFoundError,
    UnsupportedOperationError,
)
from .events import ErrorEvent, ThreadStreamEvent
from .logger import finish_request, log_failure
from .protocol import _request_adapter, encode_message, encode_sse, parse_request
from .requests import ChatKitReq, StreamingReq
from .server import Server, StreamingResult


def _request_schema() -> dict[str, Any]:
    """Embed the parser's finite request schemas at any route or mount point."""
    request = _request_adapter.json_schema()
    definitions = request.pop("$defs")

    def inline(value: Any) -> Any:
        # A reference like #/$defs/CreateThread would point to the root of
        # the OpenAPI document, outside this operation's request body.
        if isinstance(value, list):
            return [inline(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            name = value["$ref"].removeprefix("#/$defs/")
            value = {**definitions[name], **value}
            del value["$ref"]
        if "discriminator" in value:
            # Each branch has a const tag. A default on the Python class
            # does not make that tag optional when decoding a union.
            tag = value["discriminator"]["propertyName"]
            value = {**value, "required": [tag], "type": "object"}
            del value["discriminator"]
        return {key: inline(child) for key, child in value.items()}

    schema = inline(request)
    streams = {model.model_fields["type"].default for model in get_args(StreamingReq)}
    for operation in schema["oneOf"]:
        name = operation["properties"]["type"]["const"]
        reply = "event stream" if name in streams else "JSON reply"
        operation["title"] = f"{name} ({reply})"
    return schema


def chatkit_openapi() -> dict[str, Any]:
    """Describe each ChatKit request and both reply formats for FastAPI's openapi_extra.

    This is route documentation. The adapter still reads the bounded body and
    validates operation-specific parameters after authentication.
    """

    def reply(description: str, *, success: bool = False) -> dict[str, Any]:
        schema: dict[str, Any] = {"type": "object"}
        if not success:
            schema["required"] = ["detail"]
            schema["properties"] = {"detail": {"type": ["string", "array"]}}
        content = {"application/json": {"schema": schema}}
        if success:
            content["text/event-stream"] = {"schema": {"type": "string"}}
        headers: dict[str, Any] = {"X-Request-ID": {"schema": {"type": "string"}}}
        if success:
            for kind in ("Thread", "Turn"):
                headers[f"X-Turnspan-{kind}-ID"] = {
                    "description": f"Percent-encoded {kind.lower()} ID for a new stream with live input enabled.",
                    "schema": {"type": "string"},
                }
        return {
            "description": description,
            "headers": headers,
            "content": content,
        }

    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": _request_schema(),
                    "example": {"type": "threads.list", "params": {}},
                }
            },
        },
        "responses": {
            "200": reply(
                "JSON reply or a stream of ChatKit events. Check the stream for errors after it starts.",
                success=True,
            ),
            "400": reply("Malformed JSON."),
            "404": reply("Resource unavailable."),
            "409": reply("Conversation state changed."),
            "413": reply("Request exceeds the body limit."),
            "422": reply("Invalid or unsupported operation."),
            "500": reply("Operation failed before streaming."),
        },
    }


def _response_headers(request_id: str) -> dict[str, str]:
    return {"X-Request-ID": request_id, "Cache-Control": "no-store"}


def _unconfirmed_response(report: Diagnostic) -> JSONResponse:
    return JSONResponse({"detail": recovery_message(report)}, status_code=500)


@asynccontextmanager
async def _closing_task(
    coroutine: Coroutine[Any, Any, None], *, name: Stage, turn_id: str | None
) -> AsyncGenerator[asyncio.Task[None]]:
    task = asyncio.create_task(coroutine, name=name)
    primary = None
    try:
        yield task
    except BaseException as error:
        primary = error
        raise
    finally:
        cancelled = task.cancel()
        with CancelScope(shield=True):
            try:
                if cancelled and primary is None:
                    # Keep a caller cancellation arriving during a clean exit.
                    await asyncio.wait((task,))
            finally:
                try:
                    # Observe the worker after any repeated cancellation, without
                    # forwarding it into the worker's own cleanup.
                    await settle_task(task)
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    if not cancelled and primary is None:
                        raise
                    if error is not primary:
                        log_failure(name, error, turn_id=turn_id, parent=primary)


_DEFAULT_SEND_TIMEOUT = 30.0


def _validate_send_timeout(seconds: float) -> None:
    if type(seconds) not in (int, float) or not 0 < seconds <= TIMEOUT_MAX:
        raise ValueError(
            f"send_timeout_seconds must be positive and at most {TIMEOUT_MAX}."
        )


class ChatKitStreamingResponse(StreamingResponse):
    """Send a ChatKit result as SSE and close it when the HTTP response exits."""

    def __init__(
        self,
        result: StreamingResult,
        *,
        send_timeout_seconds: float = _DEFAULT_SEND_TIMEOUT,
    ) -> None:
        _validate_send_timeout(send_timeout_seconds)
        self._send_timeout_seconds = send_timeout_seconds
        self._result = result
        result._owns_request = False
        self._frames = _encode_sse_frames(self, result)
        super().__init__(
            self._frames,
            media_type="text/event-stream",
            headers={**_response_headers(result.request_id), "X-Accel-Buffering": "no"},
        )

    async def stream_events(
        self, result: StreamingResult
    ) -> AsyncIterator[ThreadStreamEvent]:
        """Yield events for SSE encoding. Override to observe or buffer events."""
        error_sent = False
        while True:
            # HTTP headers have already been sent. An unconfirmed start or finish
            # is reported by the turn runner. Only recover iterator failures here,
            # leaving encoding, transport and cancellation to their own handlers.
            try:
                event = await anext(result, None)
            except ClientDisconnect:
                raise
            except Exception as error:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise
                if not error_sent:
                    yield recovery_event(
                        log_failure(
                            Stage.READ_TURN_EVENT, error, turn_id=result.turn_id
                        )
                    )
                return
            if event is None:
                return
            if isinstance(event, ErrorEvent):
                error_sent = True
            yield event

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = self._result._request
        delivery = Delivery.SENT
        status = None
        sent = False

        async def receive_http() -> Message:
            nonlocal delivery
            message = await receive()
            if (
                message["type"] == "http.disconnect"
                and not sent
                and delivery is Delivery.SENT
            ):
                delivery = Delivery.DISCONNECTED
            return message

        async def send_http(message: Message) -> None:
            nonlocal status, delivery, sent
            try:
                # Bound each write, including headers and the empty closing body.
                # Waiting for the next model event is outside this deadline.
                async with asyncio.timeout(self._send_timeout_seconds):
                    await send(message)
            except ClientDisconnect:
                delivery = Delivery.DISCONNECTED
                raise
            except Exception as error:
                # TimeoutError is also an OSError. A timeout alone does not
                # establish that the peer closed the connection.
                if isinstance(error, OSError) and not isinstance(error, TimeoutError):
                    delivery = Delivery.DISCONNECTED
                    version = scope.get("asgi", {}).get("spec_version", "2.0")
                    if tuple(map(int, version.split("."))) >= (2, 4):
                        raise ClientDisconnect() from error
                    raise
                delivery = Delivery.FAILED
                report = log_failure(
                    Stage.CHATKIT_HTTP_SEND, error, turn_id=self._result.turn_id
                )
                request.mark_terminal(report)
                raise
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get(
                "more_body"
            ):
                sent = True

        with request.activate():
            try:
                await self._send_response(receive_http, send_http)
            except ClientDisconnect:
                delivery = Delivery.DISCONNECTED
                raise
            except asyncio.CancelledError:
                delivery = Delivery.CANCELLED
                raise
            except Exception as error:
                if delivery is Delivery.DISCONNECTED and isinstance(error, OSError):
                    raise
                delivery = Delivery.FAILED
                report = log_failure(
                    Stage.CHATKIT_HTTP_STREAM, error, turn_id=self._result.turn_id
                )
                request.mark_terminal(report)
                raise
            finally:
                finish_request(request, delivery, http_status=status)

    async def _send_response(self, receive: Receive, send: Send) -> None:
        try:
            await self._serve_http(receive, send)
        except BaseException:
            # A broken transport can coincide with a failure in producer cleanup.
            with CancelScope(shield=True):
                try:
                    await _close_after_error(self._frames, turn_id=self._result.turn_id)
                finally:
                    await _close_after_error(self._result, turn_id=self._result.turn_id)
            raise
        else:
            with CancelScope(shield=True):
                async with _closing_stream(self._result):
                    await _close_stream(self._frames)

    async def _serve_http(self, receive: Receive, send: Send) -> None:
        # Either side can finish first, including a disconnect while the
        # model is quiet. Both HTTP spec versions share one cleanup path.
        async with (
            _closing_task(
                self.listen_for_disconnect(receive),
                name=Stage.CHATKIT_HTTP_DISCONNECT,
                turn_id=self._result.turn_id,
            ) as disconnect,
            _closing_task(
                self.stream_response(send),
                name=Stage.CHATKIT_HTTP_SEND,
                turn_id=self._result.turn_id,
            ) as stream,
        ):
            finished, _ = await asyncio.wait(
                (stream, disconnect), return_when=asyncio.FIRST_COMPLETED
            )
            for task in finished:
                task.result()
        if self.background is not None:
            await self.background()


async def _encode_sse_frames(
    response: ChatKitStreamingResponse, result: StreamingResult
) -> AsyncGenerator[bytes]:
    async with _closing_stream(aiter(response.stream_events(result))) as events:
        async for event in events:
            try:
                frame = encode_sse(event)
            except Exception as error:
                log_failure(Stage.ENCODE_SSE, error, turn_id=result.turn_id)
                raise
            yield frame


def invalid_request_response(error: InvalidRequestError) -> JSONResponse:
    """Render parse errors without disclosing submitted values."""
    scope = current_request() or RequestScope()
    headers = _response_headers(scope.request_id)
    errors = error.validation_error.errors(
        include_input=False, include_context=False, include_url=False
    )
    if any(issue["type"] == "json_invalid" for issue in errors):
        return JSONResponse(
            {"detail": "Malformed JSON request body."}, status_code=400, headers=headers
        )
    detail = []
    for issue in errors:
        location = list(issue["loc"])
        issue_type = issue["type"]
        message = issue["msg"]
        if issue_type == "extra_forbidden":
            # The unrecognized key is input, not a field declared by the SDK.
            location = location[:-1]
        elif issue_type == "union_tag_invalid":
            message = "Unknown value for the type field."
            if not location:
                message = "Unknown ChatKit operation."
        elif issue_type == "union_tag_not_found" and not location:
            message = "ChatKit operation is required."
        if issue_type in ("union_tag_invalid", "union_tag_not_found") and not location:
            location = ["type"]
        if location[:4] == [
            "threads.add_structured_input",
            "params",
            "input",
            "answers",
        ]:
            # The mapping keys are application-supplied question IDs.
            location = location[:4]
        detail.append({
            "location": location,
            "message": message,
            "type": issue_type,
        })
    return JSONResponse({"detail": detail}, status_code=422, headers=headers)


# Room for 25 MB of Base64-encoded audio and its JSON envelope.
_MAX_REQUEST_BYTES = 34_000_000


class _RequestTooLarge(HTTPException):
    def __init__(self) -> None:
        scope = current_request() or RequestScope()
        super().__init__(
            413,
            "ChatKit request too large.",
            headers=_response_headers(scope.request_id),
        )


async def read_request(request: Request, *, max_bytes: int | None = None) -> ChatKitReq:
    """Read and parse one ChatKit body before constructing a server.

    Set max_bytes to lower the 34 MB limit. Oversize requests raise an HTTP
    exception with status 413. Handle InvalidRequestError for invalid JSON
    or parameters with invalid_request_response.
    """
    limit = _MAX_REQUEST_BYTES if max_bytes is None else max_bytes
    if type(limit) is not int or not 1 <= limit <= _MAX_REQUEST_BYTES:
        raise ValueError(f"max_bytes must be between 1 and {_MAX_REQUEST_BYTES}.")
    body = bytearray()
    async with aclosing(request.stream()) as chunks:
        async for chunk in chunks:
            if len(body) + len(chunk) > limit:
                raise _RequestTooLarge
            body.extend(chunk)
    return parse_request(body)


async def process_request[TContext](
    server: Server[TContext],
    request: Request,
    context: TContext,
    *,
    send_timeout_seconds: float = _DEFAULT_SEND_TIMEOUT,
) -> Response:
    """Process a ChatKit endpoint request with context supplied by the app.

    Return 413 above 34 MB, 400 for malformed JSON, 404 for a missing resource, 409 for a
    thread-state conflict, and 422 for an invalid or unsupported request.
    Return a redacted 500 for unexpected operation failures before streaming.
    Close the stream on disconnect or when one ASGI send exceeds
    send_timeout_seconds (default 30). This does not limit model execution time.
    """
    return await _http_request(server, request, context, send_timeout_seconds)


async def process_operation[TContext](
    server: Server[TContext],
    operation: ChatKitReq,
    context: TContext,
    *,
    send_timeout_seconds: float = _DEFAULT_SEND_TIMEOUT,
) -> Response:
    """Run a validated operation after the app has applied its request policy.

    Return the same JSON or streaming HTTP response as `process_request`.
    """
    return await _http_request(server, operation, context, send_timeout_seconds)


async def _http_request[TContext](
    server: Server[TContext],
    request: Request | ChatKitReq,
    context: TContext,
    send_timeout_seconds: float,
) -> Response:
    # Reject invalid configuration before reading input or accepting work.
    _validate_send_timeout(send_timeout_seconds)
    with request_scope(
        observer=server._on_diagnostic,
        finished=server._on_request_finished,
        owner=server._request_owner,
        fresh=True,
    ) as scope:
        try:
            try:
                operation = (
                    await read_request(request)
                    if isinstance(request, Request)
                    else request
                )
            except _RequestTooLarge as error:
                response = JSONResponse(
                    {"detail": error.detail}, status_code=error.status_code
                )
            except InvalidRequestError as error:
                response = invalid_request_response(error)
            except ClientDisconnect:
                raise
            except Exception as error:
                response = _unconfirmed_response(log_failure(Stage.READ_REQUEST, error))
            else:
                response = await _process_operation(
                    server, operation, context, send_timeout_seconds
                )
        except ClientDisconnect:
            finish_request(scope, Delivery.DISCONNECTED)
            raise
        except asyncio.CancelledError:
            finish_request(scope, Delivery.CANCELLED)
            raise
        response.headers.update(_response_headers(scope.request_id))
        if not isinstance(response, StreamingResponse):
            status = response.status_code
            finish_request(
                scope,
                Delivery.PREPARED,
                http_status=status,
                outcome=Outcome.REJECTED if 400 <= status < 500 else None,
            )
        return response


async def _process_operation[TContext](
    server: Server[TContext],
    operation: ChatKitReq,
    context: TContext,
    send_timeout_seconds: float,
) -> Response:
    try:
        result = await server.process(operation, context)
    except InvalidRequestError as error:
        return invalid_request_response(error)
    except NotFoundError:
        return JSONResponse({"detail": "ChatKit resource not found."}, status_code=404)
    except ConflictError:
        return JSONResponse(
            {
                "detail": "The conversation changed. Reload it and check the latest update."
            },
            status_code=409,
        )
    except (InvalidOperationError, UnsupportedOperationError) as error:
        fallback = (
            "This action is unavailable. Choose another action or contact support."
            if isinstance(error, UnsupportedOperationError)
            else "This request couldn't be applied. Check your input and the conversation."
        )
        return JSONResponse(
            {"detail": error.public_message or fallback}, status_code=422
        )
    except ClientDisconnect:
        raise
    except Exception as error:
        return _unconfirmed_response(log_failure(Stage.EXECUTE, error))

    if isinstance(result, StreamingResult):
        try:
            response = ChatKitStreamingResponse(
                result, send_timeout_seconds=send_timeout_seconds
            )
            if (
                server._live_input_store is not None
                and not result.replayed
                and result.thread_id
                and result.turn_id
            ):
                response.headers["X-Turnspan-Thread-ID"] = quote(
                    result.thread_id, safe=""
                )
                response.headers["X-Turnspan-Turn-ID"] = quote(result.turn_id, safe="")
            return response
        except BaseException as error:
            try:
                if not isinstance(error, Exception) or isinstance(
                    error, ClientDisconnect
                ):
                    raise
                return _unconfirmed_response(
                    log_failure(
                        Stage.CREATE_STREAM_RESPONSE, error, turn_id=result.turn_id
                    )
                )
            finally:
                with CancelScope(shield=True):
                    await _close_after_error(result, turn_id=result.turn_id)
    try:
        body = encode_message(result)
    except Exception as error:
        return _unconfirmed_response(log_failure(Stage.ENCODE_MESSAGE, error))
    return Response(content=body, media_type="application/json")
