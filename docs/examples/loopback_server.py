"""Run an example on a temporary HTTP port for local integration checks."""

import asyncio
import socket
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager

import uvicorn
from fastapi import FastAPI


class _LoopbackServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None]:
        # The test runner owns the process signal handlers.
        yield


@asynccontextmanager
async def serve_loopback(app: FastAPI) -> AsyncGenerator[str]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        server = _LoopbackServer(
            uvicorn.Config(
                app,
                access_log=False,
                http="h11",
                ws="none",
                proxy_headers=False,
                log_config=None,
                timeout_graceful_shutdown=2,
            )
        )
        async with asyncio.TaskGroup() as tasks:
            serving = tasks.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if serving.done():
                            raise RuntimeError("The loopback server did not start.")
                        await asyncio.sleep(0.01)
                yield f"http://{host}:{port}"
            finally:
                server.should_exit = True
                async with asyncio.timeout(5):
                    await asyncio.shield(serving)
