"""A deterministic pause inside an SDK model request."""

import asyncio
from typing import Literal

from agents.testing import ScriptedModel, assistant_message


class PartialModel(ScriptedModel):
    def __init__(self, mode: Literal["steer", "queue"], pause_after: str, reuse: bool):
        super().__init__([
            [assistant_message("First", item_id="provider-id")],
            [
                assistant_message(
                    "Revised", item_id="provider-id" if reuse else "replacement"
                )
            ],
        ])
        self.mode: Literal["steer", "queue"] = mode
        self.pause_after = pause_after
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()

    def get_live_input_mode(self) -> Literal["steer", "queue"]:
        return self.mode

    async def stream_response(self, *args, **kwargs):
        async for event in super().stream_response(*args, **kwargs):
            yield event
            if event.type == self.pause_after and not self.blocked.is_set():
                self.blocked.set()
                await self.release.wait()
