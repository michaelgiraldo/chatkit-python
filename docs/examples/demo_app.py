"""Assemble example routes around the SDK's FastAPI adapter."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from starlette.types import Lifespan

from turnspan.errors import InvalidRequestError
from turnspan.fastapi import (
    chatkit_openapi,
    invalid_request_response,
    process_operation,
    read_request,
)
from turnspan.server import Server

_DEMO_PAGE = Path(__file__).with_name("quickstart.html")


@dataclass(frozen=True, slots=True)
class DemoContext:
    """The local demo runs as a single synthetic visitor."""

    user_id: str = "local-demo"


def create_example_app[TContext](
    get_server: Callable[[Request], Server[TContext]],
    get_context: Callable[[Request], TContext],
    *,
    lifespan: Lifespan[FastAPI] | None = None,
    instructions: str | None = None,
) -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    if instructions is not None:

        @app.get("/")
        async def index() -> HTMLResponse:
            page = _DEMO_PAGE.read_text(encoding="utf-8")
            return HTMLResponse(
                page.replace("<!-- demo instructions -->", instructions)
            )

    @app.post("/chatkit", openapi_extra=chatkit_openapi())
    async def chatkit(request: Request) -> Response:
        context = get_context(request)
        try:
            operation = await read_request(request)
        except InvalidRequestError as error:
            return invalid_request_response(error)
        return await process_operation(get_server(request), operation, context)

    return app
