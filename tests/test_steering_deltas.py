"""Visible output belongs to one model response, even if the provider reuses an ID."""

import asyncio
from pathlib import Path
from typing import Literal

import pytest
from agents.testing import ModelStep, ScriptedModel, assistant_message
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseImageGenCallPartialImageEvent,
    ResponseOutputItemAddedEvent,
    ResponseOutputItemDoneEvent,
)
from openai.types.responses.response_output_item import ImageGenerationCall

from tests.helpers.steering import PartialModel
from tests.test_live_input import app, start
from tests.test_native_history import OWNER, message, run
from turnspan.events import (
    AssistantMessageContentPartTextDelta,
    GeneratedImageUpdated,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemRemovedEvent,
    ThreadItemUpdatedEvent,
)
from turnspan.models import AssistantMessageItem, GeneratedImageItem
from turnspan.operations import AddUserMessage
from turnspan.server import StreamingResult
from turnspan.turns import TurnState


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


@pytest.mark.parametrize("mode", ["queue", "steer"])
@pytest.mark.parametrize("finalized", [False, True], ids=["preview", "final"])
async def test_only_superseded_images_are_retracted(
    tmp_path: Path, mode: Literal["queue", "steer"], finalized: bool
):
    blocked = asyncio.Event()
    release = asyncio.Event()
    image = ImageGenerationCall(
        id="img_1", type="image_generation_call", status="completed", result="Mg=="
    )
    response = Response(
        id="resp_image",
        model="gpt-6.2-sol",
        object="response",
        created_at=1,
        output=[image],
        parallel_tool_calls=True,
        tool_choice="auto",
        tools=[],
        status="completed",
    )

    async def image_stream(_call):
        yield ResponseCreatedEvent(
            type="response.created",
            response=response.model_copy(
                update={"status": "in_progress", "output": []}
            ),
            sequence_number=0,
        )
        yield ResponseOutputItemAddedEvent(
            type="response.output_item.added",
            item=image.model_copy(update={"status": "in_progress", "result": None}),
            output_index=0,
            sequence_number=1,
        )
        yield ResponseImageGenCallPartialImageEvent(
            type="response.image_generation_call.partial_image",
            item_id=image.id,
            output_index=0,
            partial_image_index=1,
            partial_image_b64="MQ==",
            sequence_number=2,
        )
        if not finalized:
            blocked.set()
            await release.wait()
        yield ResponseOutputItemDoneEvent(
            type="response.output_item.done",
            item=image,
            output_index=0,
            sequence_number=3,
        )
        if finalized:
            blocked.set()
            await release.wait()
        yield ResponseCompletedEvent(
            type="response.completed", response=response, sequence_number=4
        )

    class ImageModel(ScriptedModel):
        def get_live_input_mode(self) -> Literal["queue", "steer"]:
            return mode

    model = ImageModel([
        ModelStep.stream(image_stream, output=response.output),
        [assistant_message("Revised")],
    ])
    path = tmp_path / "image.db"
    stream, thread, turn = await start(app(path, model))
    producer = app(path)
    events = []
    async with asyncio.timeout(10):
        async for event in stream:
            events.append(event)
            if finalized:
                ready = isinstance(event, ThreadItemDoneEvent) and isinstance(
                    event.item, GeneratedImageItem
                )
            else:
                ready = isinstance(event, ThreadItemUpdatedEvent) and isinstance(
                    event.update, GeneratedImageUpdated
                )
            if ready:
                await blocked.wait()
                await producer.steer(
                    thread, turn, "Change course", OWNER, message_id="edit"
                )
                if mode == "queue":
                    release.set()
    assert stream.final_state is TurnState.COMPLETED
    image_added, reply_added = [
        e for e in events if isinstance(e, ThreadItemAddedEvent)
    ]
    assert isinstance(image_added.item, GeneratedImageItem)
    assert isinstance(reply_added.item, AssistantMessageItem)
    removed = [e for e in events if isinstance(e, ThreadItemRemovedEvent)]
    page = await producer.store.load_thread_items(thread, None, 10, "asc", OWNER)
    saved = [i.id for i in page.data if isinstance(i, GeneratedImageItem)]
    if mode == "steer":
        assert removed == [ThreadItemRemovedEvent(item_id=image_added.item.id)]
        assert events.index(removed[0]) < events.index(reply_added)
        assert not saved
    else:
        assert not removed
        assert saved == [image_added.item.id]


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
