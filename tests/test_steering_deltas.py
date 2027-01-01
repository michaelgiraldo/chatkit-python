"""Visible text belongs to one model response, even if the provider reuses an ID."""

import asyncio
from pathlib import Path
from typing import Literal

import pytest
from agents.testing import ScriptedModel, assistant_message

from tests.test_live_input import app, start
from tests.test_native_history import OWNER, message, run
from turnspan.events import (
    AssistantMessageContentPartTextDelta,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemRemovedEvent,
    ThreadItemUpdatedEvent,
)
from turnspan.models import AssistantMessageItem
from turnspan.operations import AddUserMessage
from turnspan.server import StreamingResult
from turnspan.turns import TurnState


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


@pytest.mark.parametrize(
    "pause_after", ["response.output_text.delta", "response.output_item.done"]
)
@pytest.mark.parametrize("reuse", [False, True])
@pytest.mark.parametrize("mode", ["queue", "steer"])
async def test_interrupted_message_is_retracted_before_replacement(
    tmp_path: Path, pause_after: str, reuse: bool, mode: Literal["queue", "steer"]
):
    path = tmp_path / "deltas.db"
    model = PartialModel(mode, pause_after, reuse)
    server = app(path, model)
    stream, thread, turn = await start(server)
    producer = app(path)
    events = []
    async with asyncio.timeout(10):
        async for event in stream:
            events.append(event)
            if (
                isinstance(event, ThreadItemUpdatedEvent)
                and isinstance(event.update, AssistantMessageContentPartTextDelta)
                and event.update.delta == "First"
            ):
                # Wait until the browser has the delta and the model has
                # reached the intended interruption point.
                await model.blocked.wait()
                await producer.steer(
                    thread, turn, "Change course", OWNER, message_id="edit"
                )
                if mode == "queue":
                    model.release.set()
    assert stream.final_state is TurnState.COMPLETED
    first, second = [
        e
        for e in events
        if isinstance(e, ThreadItemAddedEvent)
        and isinstance(e.item, AssistantMessageItem)
    ]
    assert first.item.id != second.item.id
    removed = [e for e in events if isinstance(e, ThreadItemRemovedEvent)]
    if mode == "steer":
        assert removed == [ThreadItemRemovedEvent(item_id=first.item.id)]
        assert events.index(first) < events.index(removed[0]) < events.index(second)
    else:
        assert not removed
    done = [
        e.item
        for e in events
        if isinstance(e, ThreadItemDoneEvent)
        and isinstance(e.item, AssistantMessageItem)
    ]
    expected = ["Revised"] if mode == "steer" else ["First", "Revised"]
    assert [item.content[0].text for item in done] == expected
    page = await producer.store.load_thread_items(thread, None, 10, "asc", OWNER)
    assert [
        item for item in page.data if isinstance(item, AssistantMessageItem)
    ] == done

    replay = ScriptedModel([[assistant_message("Done")]])
    following = await app(path, replay).execute(
        AddUserMessage(thread_id=thread, input=message("Continue")), OWNER
    )
    assert isinstance(following, StreamingResult)
    await run(following)
    history = str(replay.calls[0].input)
    assert history.count("Revised") == history.count("Change course") == 1
    assert ("First" in history) == (mode == "queue")


async def test_close_on_retraction_preserves_accepted_reply(tmp_path: Path):
    path = tmp_path / "deltas.db"
    first = ScriptedModel([[assistant_message("Accepted", item_id="provider-id")]])
    initial, thread, _ = await start(app(path, first))
    await run(initial)

    model = PartialModel("steer", "response.output_item.done", reuse=True)
    stream = await app(path, model).execute(
        AddUserMessage(thread_id=thread, input=message("Follow-up")), OWNER
    )
    assert isinstance(stream, StreamingResult) and stream.turn_id
    producer = app(path)
    async with asyncio.timeout(10), stream:
        async for event in stream:
            if isinstance(event, ThreadItemUpdatedEvent) and isinstance(
                event.update, AssistantMessageContentPartTextDelta
            ):
                await model.blocked.wait()
                await producer.steer(
                    thread, stream.turn_id, "Change course", OWNER, message_id="edit"
                )
            if isinstance(event, ThreadItemRemovedEvent):
                break
        else:
            pytest.fail("The superseded reply remained visible.")
    page = await producer.store.load_thread_items(thread, None, 10, "asc", OWNER)
    assert [
        item.content[0].text
        for item in page.data
        if isinstance(item, AssistantMessageItem)
    ] == ["Accepted"]
