import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore, seed_thread
from tests.helpers.server import (
    DEFAULT_CONTEXT,
    make_server,
)
from tests.helpers.storage_contract import make_thread, tool_invocation
from tests.helpers.turn_server import RecordingServer
from turnspan.actions import Action, IncomingAction
from turnspan.errors import ErrorCode, StreamError, UnsupportedOperationError
from turnspan.events import (
    ErrorEvent,
    ProgressUpdateEvent,
    StreamOptionsEvent,
    SyncCustomActionResponse,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadStreamEvent,
)
from turnspan.models import (
    AssistantMessageContent,
    AssistantMessageItem,
    ClientToolCallItem,
    InferenceOptions,
    StructuredInputFreeform,
    StructuredInputItem,
    StructuredInputMultipleChoice,
    StructuredInputMultipleChoiceOption,
    ThreadMetadata,
    UserMessageInput,
    UserMessageTextContent,
    WidgetItem,
)
from turnspan.requests import (
    ClientToolCallbackResult,
    ItemFeedbackParams,
    ItemsFeedbackReq,
    StructuredInputAnswerSubmission,
    StructuredInputSubmission,
    ThreadAddClientToolOutputParams,
    ThreadAddStructuredInputParams,
    ThreadCreateParams,
    ThreadCustomActionParams,
    ThreadsAddClientToolOutputReq,
    ThreadsAddStructuredInputReq,
    ThreadsCreateReq,
    ThreadsCustomActionReq,
    ThreadsSyncCustomActionReq,
)
from turnspan.store import NotFoundError
from turnspan.turns import (
    ClientToolRequest,
    ClientToolTurn,
    ReplaceWidget,
    StructuredInputTurn,
    Turn,
    TurnOutcome,
    TurnState,
    UserMessageTurn,
    WidgetActionTurn,
    _RunEvent,
)
from turnspan.widgets import Card, Text


async def test_respond_with_tool_call():
    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        thread = turn.thread
        if isinstance(turn.input, UserMessageTurn):
            yield ClientToolRequest(
                item=ClientToolCallItem(
                    id="msg_1",
                    created_at=datetime.now(UTC),
                    name="tool_call_1",
                    arguments={"arg1": "val1", "arg2": False},
                    thread_id=thread.id,
                ),
                call_id="provider_call_1",
            )
        elif isinstance(turn.input, ClientToolTurn):
            assert turn.input.invocation.call_id == "provider_call_1"
            yield ThreadItemDoneEvent(
                item=AssistantMessageItem(
                    id="msg_2",
                    content=[
                        AssistantMessageContent(text="Glad the tool call succeeded!")
                    ],
                    created_at=datetime.now(UTC),
                    thread_id=thread.id,
                ),
            )

    with make_server(responder) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Hello, world!")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )

        assert len(events) == 4
        assert events[0].type == "thread.created"
        thread = events[0].thread

        assert events[1].type == "thread.item.done"
        assert events[1].item.type == "user_message"

        assert events[2].type == "stream_options"

        assert events[3].type == "thread.item.done"
        assert events[3].item.type == "client_tool_call"
        assert events[3].item.id == "msg_1"
        assert events[3].item.name == "tool_call_1"
        assert events[3].item.arguments == {"arg1": "val1", "arg2": False}
        assert "provider_call_1" not in events[3].model_dump_json()

        events = await server.process_streaming(
            ThreadsAddClientToolOutputReq(
                params=ThreadAddClientToolOutputParams(
                    thread_id=thread.id,
                    result=ClientToolCallbackResult(
                        item_id="msg_1", output={"text": "Wow!"}
                    ),
                )
            )
        )

        assert len(events) == 2
        assert events[0].type == "stream_options"
        assert events[1].type == "thread.item.done"
        assert events[1].item.type == "assistant_message"


async def test_calls_action(tmp_path: Path):
    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        thread = turn.thread
        if isinstance(turn.input, WidgetActionTurn):
            sender = turn.input.sender
            assert sender is not None
            yield await server.update_thread(turn, {"title": "Updated by action"})
            yield ReplaceWidget(sender, Card(children=[Text(value="Email sent!")]))
            return

        yield ThreadItemDoneEvent(
            item=WidgetItem(
                id="widget_1",
                type="widget",
                created_at=datetime.now(UTC),
                thread_id=thread.id,
                widget=Card(
                    children=[
                        Text(
                            key="text_1",
                            value="test",
                        )
                    ],
                ).build(),
            ),
        )

    server = RecordingServer(tmp_path, responder, stream_action_names=("create_user",))
    events = await server.consume(
        ThreadsCreateReq(
            params=ThreadCreateParams(
                input=UserMessageInput(
                    content=[UserMessageTextContent(text="Show widget")],
                    attachments=[],
                    inference_options=InferenceOptions(),
                )
            )
        )
    )
    thread = next(event.thread for event in events if event.type == "thread.created")
    widget_item = next(
        event.item
        for event in events
        if isinstance(event, ThreadItemDoneEvent) and isinstance(event.item, WidgetItem)
    )

    action = IncomingAction(type="create_user", payload={"user_id": "123"})
    stream = await server.open_stream(
        ThreadsCustomActionReq(
            params=ThreadCustomActionParams(
                thread_id=thread.id, item_id=widget_item.id, action=action
            )
        )
    )
    events = [event async for event in stream]

    assert len(server.finished) == 2
    action_turn, outcome, _ = server.finished[-1]
    assert action_turn == server.received[-1]
    assert action_turn.input == WidgetActionTurn(action=action, sender=widget_item)
    assert action_turn.id == stream.turn_id
    assert action_turn.thread.id == thread.id
    assert outcome is TurnOutcome.COMPLETED
    assert stream.final_state is TurnState.COMPLETED
    assert (
        await server.store.load_turn_state(thread.id, action_turn.id, DEFAULT_CONTEXT)
        is TurnState.COMPLETED
    )

    stream_options, thread_updated, widget_updated = events
    assert isinstance(stream_options, StreamOptionsEvent)
    assert thread_updated.type == "thread.updated"
    assert thread_updated.thread.title == "Updated by action"
    assert isinstance(widget_updated, ThreadItemReplacedEvent)
    assert isinstance(widget_updated.item, WidgetItem)
    assert (
        widget_updated.item.widget == Card(children=[Text(value="Email sent!")]).build()
    )


@pytest.mark.parametrize("outcome", [TurnOutcome.FAILED, TurnOutcome.CANCELLED])
async def test_widget_action_finalization(tmp_path: Path, outcome: TurnOutcome):
    paused = asyncio.Event()
    responder_closed = asyncio.Event()

    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        assert isinstance(turn.input, WidgetActionTurn)
        assert turn.input.sender is None
        try:
            if outcome is TurnOutcome.FAILED:
                raise StreamError(ErrorCode.STREAM_ERROR)
            yield ProgressUpdateEvent(text="Waiting")
            paused.set()
            await asyncio.Future()
        finally:
            responder_closed.set()

    server = RecordingServer(
        tmp_path, responder, stream_action_names=("synthetic_action",)
    )
    thread = ThreadMetadata(id="synthetic-action-thread", created_at=datetime.now(UTC))
    await seed_thread(server.store, thread, DEFAULT_CONTEXT)
    request = ThreadsCustomActionReq(
        params=ThreadCustomActionParams(
            thread_id=thread.id, action=IncomingAction(type="synthetic_action")
        )
    )
    stream = await server.open_stream(request)

    if outcome is TurnOutcome.CANCELLED:
        assert isinstance(await anext(stream), StreamOptionsEvent)
        assert isinstance(await anext(stream), ProgressUpdateEvent)
        reader = asyncio.create_task(anext(stream))
        try:
            async with asyncio.timeout(5):
                await paused.wait()
        finally:
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
        assert reader.cancelled()
    else:
        _, error_event = [event async for event in stream]
        assert isinstance(error_event, ErrorEvent)
        assert error_event.code == ErrorCode.STREAM_ERROR

    await stream.aclose()
    assert responder_closed.is_set()
    ((turn, recorded_outcome, _),) = server.finished
    assert recorded_outcome is outcome
    assert stream.final_state is TurnState(outcome.value)
    assert await server.store.load_turn_state(
        thread.id, turn.id, DEFAULT_CONTEXT
    ) is TurnState(outcome.value)


async def test_streaming_widget_actions_require_opt_in():
    with (
        make_server() as server,
        patch.object(server.store, "begin_turn") as begin_turn,
    ):
        request = ThreadsCustomActionReq(
            params=ThreadCustomActionParams(
                thread_id="synthetic-thread", action=IncomingAction(type="update")
            )
        )
        with pytest.raises(
            UnsupportedOperationError, match="This streaming action is unavailable"
        ):
            await server.process(request, DEFAULT_CONTEXT)
        begin_turn.assert_not_awaited()


async def test_add_structured_input_replaces_item_with_custom_answer_and_resumes_response():
    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        if isinstance(turn.input, UserMessageTurn):
            yield ThreadItemDoneEvent(
                item=StructuredInputItem(
                    id="si_1",
                    thread_id=thread.id,
                    created_at=datetime.now(UTC),
                    inputs=[
                        StructuredInputMultipleChoice(
                            id="subject",
                            question="Which subject is this lesson for?",
                            options=[
                                StructuredInputMultipleChoiceOption(value="Math"),
                                StructuredInputMultipleChoiceOption(value="Science"),
                            ],
                        ),
                        StructuredInputFreeform(
                            id="details",
                            question="Anything else to know?",
                        ),
                    ],
                )
            )
            return

        assert isinstance(turn.input, StructuredInputTurn)
        yield ThreadItemDoneEvent(
            item=AssistantMessageItem(
                id="msg_after_structured_input",
                content=[AssistantMessageContent(text="Thanks, continuing now.")],
                created_at=datetime.now(UTC),
                thread_id=thread.id,
            )
        )

    with make_server(responder) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Plan a lesson")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )
        thread = next(
            event.thread for event in events if isinstance(event, ThreadCreatedEvent)
        )

        events = await server.process_streaming(
            ThreadsAddStructuredInputReq(
                params=ThreadAddStructuredInputParams(
                    thread_id=thread.id,
                    item_id="si_1",
                    input=StructuredInputSubmission(
                        status="answered",
                        answers={
                            "subject": StructuredInputAnswerSubmission(
                                values=["Private class"]
                            ),
                            "details": StructuredInputAnswerSubmission(
                                values=["Please include group work."]
                            ),
                        },
                    ),
                )
            )
        )

        replaced_event = next(
            event for event in events if isinstance(event, ThreadItemReplacedEvent)
        )
        assert isinstance(replaced_event.item, StructuredInputItem)
        assert replaced_event.item.status == "answered"
        assert replaced_event.item.inputs[0].answer is not None
        assert replaced_event.item.inputs[0].answer.values == ["Private class"]
        assert replaced_event.item.inputs[1].answer is not None
        assert replaced_event.item.inputs[1].answer.values == [
            "Please include group work."
        ]

        persisted_item = await server.store.load_item(
            thread.id,
            "si_1",
            DEFAULT_CONTEXT,
        )
        assert persisted_item == replaced_event.item
        assert any(
            isinstance(event, ThreadItemDoneEvent)
            and isinstance(event.item, AssistantMessageItem)
            and event.item.id == "msg_after_structured_input"
            for event in events
        )


async def test_add_structured_input_treats_omitted_answers_as_skipped():
    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        if isinstance(turn.input, UserMessageTurn):
            yield ThreadItemDoneEvent(
                item=StructuredInputItem(
                    id="si_1",
                    thread_id=thread.id,
                    created_at=datetime.now(UTC),
                    inputs=[
                        StructuredInputMultipleChoice(
                            id="subject",
                            question="Which subject is this lesson for?",
                            options=[
                                StructuredInputMultipleChoiceOption(value="Math"),
                                StructuredInputMultipleChoiceOption(value="Science"),
                            ],
                        ),
                        StructuredInputFreeform(
                            id="details",
                            question="Anything else to know?",
                        ),
                    ],
                )
            )

    with make_server(responder) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Plan a lesson")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )
        thread = next(
            event.thread for event in events if isinstance(event, ThreadCreatedEvent)
        )

        events = await server.process_streaming(
            ThreadsAddStructuredInputReq(
                params=ThreadAddStructuredInputParams(
                    thread_id=thread.id,
                    item_id="si_1",
                    input=StructuredInputSubmission(
                        status="answered",
                        answers={
                            "subject": StructuredInputAnswerSubmission(values=["Math"]),
                        },
                    ),
                )
            )
        )

        replaced_event = next(
            event for event in events if isinstance(event, ThreadItemReplacedEvent)
        )
        assert isinstance(replaced_event.item, StructuredInputItem)
        subject_answer = replaced_event.item.inputs[0].answer
        assert subject_answer is not None
        assert subject_answer.values == ["Math"]
        details_answer = replaced_event.item.inputs[1].answer
        assert details_answer is not None
        assert details_answer.skipped


async def test_add_structured_input_ignores_unknown_answer_ids(caplog):
    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        if isinstance(turn.input, UserMessageTurn):
            yield ThreadItemDoneEvent(
                item=StructuredInputItem(
                    id="si_1",
                    thread_id=thread.id,
                    created_at=datetime.now(UTC),
                    inputs=[
                        StructuredInputFreeform(
                            id="details",
                            question="Anything else to know?",
                        ),
                    ],
                )
            )

    with make_server(responder) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Plan a lesson")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )
        thread = next(
            event.thread for event in events if isinstance(event, ThreadCreatedEvent)
        )

        events = await server.process_streaming(
            ThreadsAddStructuredInputReq(
                params=ThreadAddStructuredInputParams(
                    thread_id=thread.id,
                    item_id="si_1",
                    input=StructuredInputSubmission(
                        status="answered",
                        answers={
                            "details": StructuredInputAnswerSubmission(
                                values=["Please include group work."]
                            ),
                            "PRIVATE_QUESTION_KEY": StructuredInputAnswerSubmission(
                                values=["ignored"]
                            ),
                        },
                    ),
                )
            )
        )

        replaced_event = next(
            event for event in events if isinstance(event, ThreadItemReplacedEvent)
        )
        assert isinstance(replaced_event.item, StructuredInputItem)
        answer = replaced_event.item.inputs[0].answer
        assert answer is not None
        assert answer.values == ["Please include group work."]
        assert "1 unknown" in caplog.text
        assert "PRIVATE_QUESTION_KEY" not in caplog.text


async def test_add_structured_input_truncates_extra_single_choice_values():
    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        yield ThreadItemDoneEvent(
            item=StructuredInputItem(
                id="si_1",
                thread_id=thread.id,
                created_at=datetime.now(UTC),
                inputs=[
                    StructuredInputMultipleChoice(
                        id="subject",
                        question="Which subject is this lesson for?",
                        options=[
                            StructuredInputMultipleChoiceOption(value="Math"),
                            StructuredInputMultipleChoiceOption(value="Science"),
                        ],
                    ),
                ],
            )
        )

    with make_server(responder) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Plan a lesson")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )
        thread = next(
            event.thread for event in events if isinstance(event, ThreadCreatedEvent)
        )

        events = await server.process_streaming(
            ThreadsAddStructuredInputReq(
                params=ThreadAddStructuredInputParams(
                    thread_id=thread.id,
                    item_id="si_1",
                    input=StructuredInputSubmission(
                        status="answered",
                        answers={
                            "subject": StructuredInputAnswerSubmission(
                                values=["Math", "Science"],
                            ),
                        },
                    ),
                )
            )
        )

        replaced_event = next(
            event for event in events if isinstance(event, ThreadItemReplacedEvent)
        )
        assert isinstance(replaced_event.item, StructuredInputItem)
        answer = replaced_event.item.inputs[0].answer
        assert answer is not None
        assert answer.values == ["Math"]

        persisted_item = await server.store.load_item(
            thread.id,
            "si_1",
            DEFAULT_CONTEXT,
        )
        assert isinstance(persisted_item, StructuredInputItem)
        assert persisted_item.status == "answered"
        assert persisted_item.inputs[0].answer == answer


async def test_calls_action_sync():
    sync_actions = []

    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        yield ThreadItemDoneEvent(
            item=WidgetItem(
                id="widget_1",
                type="widget",
                created_at=datetime.now(UTC),
                thread_id=thread.id,
                widget=Card(
                    children=[
                        Text(
                            key="text_1",
                            value="test",
                        )
                    ],
                ).build(),
            ),
        )

    def sync_action(
        thread: ThreadMetadata,
        action: Action[str, Any],
        sender: WidgetItem | None,
        context: Any,
    ) -> ReplaceWidget:
        sync_actions.append((action, sender))
        assert sender

        return ReplaceWidget(sender, Card(children=[Text(value="Email sent!")]))

    with make_server(responder, sync_action_callback=sync_action) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Show widget")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )
        thread = next(
            event.thread for event in events if event.type == "thread.created"
        )
        widget_item = next(
            event.item
            for event in events
            if isinstance(event, ThreadItemDoneEvent)
            and isinstance(event.item, WidgetItem)
        )

        response = await server.process_non_streaming(
            ThreadsSyncCustomActionReq(
                params=ThreadCustomActionParams(
                    thread_id=thread.id,
                    item_id=widget_item.id,
                    action=IncomingAction(
                        type="create_user", payload={"user_id": "123"}
                    ),
                )
            )
        )
        assert isinstance(response, SyncCustomActionResponse)

        assert sync_actions
        assert sync_actions[0] == (
            IncomingAction(type="create_user", payload={"user_id": "123"}),
            widget_item,
        )
        assert response.updated_item == widget_item.model_copy(
            update={"widget": Card(children=[Text(value="Email sent!")]).build()}
        )


async def test_add_feedback():
    called = []

    def handle_feedback(thread_id, item_ids, feedback, context):
        called.append((thread_id, item_ids, feedback, context))

    async def responder(turn: Turn[RequestContext]) -> AsyncIterator[ThreadStreamEvent]:
        thread = turn.thread
        yield ThreadItemDoneEvent(
            item=AssistantMessageItem(
                id="assistant_msg_1",
                content=[
                    AssistantMessageContent(text="Feedback received!"),
                ],
                created_at=datetime.now(UTC),
                thread_id=thread.id,
            ),
        )
        yield ThreadItemDoneEvent(
            item=WidgetItem(
                id="widget_1",
                type="widget",
                created_at=datetime.now(UTC),
                widget=Card(
                    children=[Text(key="text", value="Widget content")]
                ).build(),
                thread_id=thread.id,
            ),
        )

    with make_server(responder, handle_feedback=handle_feedback) as server:
        events = await server.process_streaming(
            ThreadsCreateReq(
                params=ThreadCreateParams(
                    input=UserMessageInput(
                        content=[UserMessageTextContent(text="Test feedback")],
                        attachments=[],
                        inference_options=InferenceOptions(),
                    )
                )
            )
        )
        thread = next(
            event.thread for event in events if event.type == "thread.created"
        )

        await server.process_non_streaming(
            ItemsFeedbackReq(
                params=ItemFeedbackParams(
                    thread_id=thread.id,
                    item_ids=["assistant_msg_1"],
                    kind="positive",
                )
            )
        )
        await server.process_non_streaming(
            ItemsFeedbackReq(
                params=ItemFeedbackParams(
                    thread_id=thread.id,
                    item_ids=["widget_1"],
                    kind="negative",
                )
            )
        )

        assert len(called) == 2
        assert called[0][0] == thread.id
        assert called[0][1] == ["assistant_msg_1"]
        assert called[0][2] == "positive"

        assert called[1][0] == thread.id
        assert called[1][1] == ["widget_1"]
        assert called[1][2] == "negative"


@pytest.mark.parametrize(
    "status", ["pending", "cancelled", "completed", "unregistered"]
)
async def test_feedback_respects_client_tool_visibility(status, tmp_path: Path):
    calls = []
    thread = make_thread()
    path = tmp_path / "feedback.sqlite"
    store = SQLiteStore(path)
    tool = ClientToolCallItem(
        id="tool",
        thread_id=thread.id,
        name="choose",
        arguments={},
        created_at=thread.created_at,
    )
    with make_server(
        store=store, handle_feedback=lambda *args: calls.append(args)
    ) as server:
        await store.begin_turn(thread.id, "turn", DEFAULT_CONTEXT, create_thread=thread)
        await store.start_turn(thread.id, "turn", DEFAULT_CONTEXT)
        await store.register_client_tool_call(
            thread.id, tool, tool_invocation(tool, "turn"), DEFAULT_CONTEXT
        )
        if status == "cancelled":
            await store.cancel_client_tool_call(
                thread.id, tool.id, DEFAULT_CONTEXT, turn_id="turn"
            )
        elif status == "completed":
            await store.claim_client_tool(
                thread.id, tool.id, "chosen", DEFAULT_CONTEXT, next_turn_id="next"
            )
        elif status == "unregistered":
            # Older databases can contain pending display items without a callback record.
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(
                    "DELETE FROM client_tool_callbacks WHERE id = ?", (tool.id,)
                )

        request = ItemsFeedbackReq(
            params=ItemFeedbackParams(
                thread_id=thread.id, item_ids=[tool.id], kind="positive"
            )
        )
        if status in {"cancelled", "unregistered"}:
            with pytest.raises(NotFoundError):
                await server.process_non_streaming(request)
            assert calls == []
        else:
            await server.process_non_streaming(request)
            assert calls == [(thread.id, [tool.id], "positive", DEFAULT_CONTEXT)]
