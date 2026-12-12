"""HTTP responses for FastAPI apps using ChatKit."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from anyio import CancelScope
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from ._request import request_scope
from ._stream import _close_after_error, _close_stream, _closing_stream
from ._tasks import settle_task, wait_for_task
from .errors import (
    ConflictError,
    InvalidOperationError,
    InvalidRequestError,
    NotFoundError,
    UnsupportedOperationError,
)
from .events import ThreadStreamEvent
from .logger import log_failure
from .protocol import encode_message, encode_sse, parse_request
from .requests import ChatKitReq
from .server import Server, StreamingResult


@asynccontextmanager
async def _closing_task(
    coroutine: Coroutine[Any, Any, None], *, name: str, turn_id: str | None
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
                        log_failure(name, error, turn_id=turn_id)


class ChatKitStreamingResponse(StreamingResponse):
    """Send a ChatKit result as SSE and close it when the HTTP response exits."""

    def __init__(self, result: StreamingResult) -> None:
        self._result = result
        self._frames = _encode_sse_frames(self, result)
        super().__init__(
            self._frames,
            media_type="text/event-stream",
            headers={"X-Request-ID": result.request_id},
        )

    async def stream_events(
        self, result: StreamingResult
    ) -> AsyncIterator[ThreadStreamEvent]:
        """Yield events for SSE encoding. Override to observe or buffer events."""
        async for event in result:
            yield event

    async def stream_response(self, send: Send) -> None:
        async with _closing_task(
            super().stream_response(send),
            name="chatkit-http-send",
            turn_id=self._result.turn_id,
        ) as stream:
            await wait_for_task(stream)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with self._result._request.activate():
            await self._send_response(scope, receive, send)

    async def _send_response(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self._serve_http(scope, receive, send)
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

    async def _serve_http(self, scope: Scope, receive: Receive, send: Send) -> None:
        version = scope.get("asgi", {}).get("spec_version", "2.0")
        if scope["type"] != "http" or tuple(map(int, version.split("."))) < (2, 4):
            return await super().__call__(scope, receive, send)

        async def send_http(message: Message) -> None:
            try:
                await send(message)
            except OSError as error:
                raise ClientDisconnect() from error

        async with (
            _closing_task(
                self.listen_for_disconnect(receive),
                name="chatkit-http-disconnect",
                turn_id=self._result.turn_id,
            ) as disconnect,
            _closing_task(
                self.stream_response(send_http),
                name="chatkit-http-stream",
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
                log_failure("encode_sse", error, turn_id=result.turn_id)
                raise
            yield frame


def invalid_request_response(error: InvalidRequestError) -> JSONResponse:
    """Render parse errors without disclosing submitted values."""
    with request_scope() as scope:
        headers = {"X-Request-ID": scope.request_id}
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


async def process_request[TContext](
    server: Server[TContext],
    request: Request,
    context: TContext,
) -> Response:
    """Process a ChatKit endpoint request with context supplied by the app.

    Return 400 for malformed JSON, 404 for a missing resource, 409 for a
    thread-state conflict, and 422 for an invalid or unsupported request.
    Close the event stream on disconnect.
    """
    with request_scope(observer=server._on_diagnostic, fresh=True):
        try:
            operation = parse_request(await request.body())
        except InvalidRequestError as error:
            return invalid_request_response(error)
        return await process_operation(server, operation, context)


async def process_operation[TContext](
    server: Server[TContext],
    operation: ChatKitReq,
    context: TContext,
) -> Response:
    """Run a validated operation after the app has applied its request policy.

    Return the same JSON or streaming HTTP response as `process_request`.
    """
    with request_scope(observer=server._on_diagnostic) as scope:
        response = await _process_operation(server, operation, context)
        response.headers["X-Request-ID"] = scope.request_id
        return response


async def _process_operation[TContext](
    server: Server[TContext],
    operation: ChatKitReq,
    context: TContext,
) -> Response:
    try:
        result = await server.process(operation, context)
    except InvalidRequestError as error:
        return invalid_request_response(error)
    except NotFoundError:
        return JSONResponse({"detail": "ChatKit resource not found."}, status_code=404)
    except ConflictError:
        return JSONResponse(
            {"detail": "The request conflicts with the current thread state."},
            status_code=409,
        )
    except (InvalidOperationError, UnsupportedOperationError) as error:
        return JSONResponse({"detail": str(error)}, status_code=422)

    if isinstance(result, StreamingResult):
        try:
            return ChatKitStreamingResponse(result)
        except BaseException:
            with CancelScope(shield=True):
                await _close_after_error(result, turn_id=result.turn_id)
            raise
    try:
        body = encode_message(result)
    except Exception as error:
        log_failure(f"{operation.type}.encode", error)
        raise
    return Response(content=body, media_type="application/json")
