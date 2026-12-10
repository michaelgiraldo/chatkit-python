import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from typing import Literal

import httpx2
import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    RunContextWrapper,
    Runner,
    StopAtTools,
    function_tool,
    output_guardrail,
)
from agents.testing import ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext
from fastapi import FastAPI, Request
from starlette.types import Message, Scope

from tests._types import RequestContext
from tests.helpers.mock_store import SQLiteStore
from tests.helpers.provider import client_tool_stream, mock_client, responses_stream
from tests.helpers.server import DEFAULT_CONTEXT, decode_event
from tests.helpers.turn_server import RecordingServer, create_thread
from turnspan._agent_stream import stream_agent_response
from turnspan.actions import IncomingAction
from turnspan.agents import AgentContext
from turnspan.errors import CustomStreamError, ErrorCode, InvalidOperationError
from turnspan.events import (
    ErrorEvent,
    ProgressUpdateEvent,
    ThreadCreatedEvent,
    ThreadItemDoneEvent,
    ThreadStreamEvent,
)
from turnspan.fastapi import process_request
from turnspan.models import (
    AssistantMessageItem,
    AssistantMessagePhase,
    InferenceOptions,
    Thread,
    ThreadMetadata,
    UserMessageInput,
    UserMessageItem,
    UserMessageTextContent,
)
from turnspan.operations import StreamWidgetAction
from turnspan.protocol import encode_message
from turnspan.requests import (
    ThreadAddUserMessageParams,
    ThreadGetByIdParams,
    ThreadsAddUserMessageReq,
    ThreadsGetByIdReq,
)
from turnspan.server import Server, StreamingResult
from turnspan.turns import (
    TextReply,
    Turn,
    TurnOutcome,
    TurnState,
    UserMessageTurn,
    _RunEvent,
)


def make_reviewed_server(path: Path, agent: Agent) -> RecordingServer:
    async def respond(turn: Turn[RequestContext]) -> AsyncIterator[_RunEvent]:
        context = AgentContext(
            thread=turn.thread,
            store=server.store,
            request_context=turn.context,
            resume_from=None,
        )
        # This UI event is outside the final output inspected by the SDK.
        await context.emit(ProgressUpdateEvent(text="Unreviewed progress"))
        assert isinstance(turn.input, UserMessageTurn)
        (part,) = turn.input.message.content
        assert isinstance(part, UserMessageTextContent)
        result = Runner.run_streamed(
            agent,
            part.text,
            context=context,
            run_config=RunConfig(tracing_disabled=True),
        )
        async with aclosing(
            stream_agent_response(context, result, delivery="reviewed_text")
        ) as events:
            async for event in events:
                yield event

    server = RecordingServer(path, respond)
    return server


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_rejected_new_message_stays_out_of_later_model_input(
    tmp_path: Path, delivery: Literal["streaming", "reviewed_text"]
):
    rejected_text = "Synthetic rejected input"
    provider_inputs: list[list[dict[str, object]]] = []
    store = SQLiteStore(tmp_path / "prepare.sqlite")

    async def prepare_user_message(
        thread: ThreadMetadata, item: UserMessageItem, context: RequestContext
    ) -> UserMessageItem:
        (part,) = item.content
        assert isinstance(part, UserMessageTextContent)
        if part.text == rejected_text:
            raise InvalidOperationError("Message declined.")
        return item

    @output_guardrail
    async def approve(_context, _agent, _output: str) -> GuardrailFunctionOutput:
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    def provider(request: httpx2.Request) -> httpx2.Response:
        provider_inputs.append(json.loads(request.content)["input"])
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=responses_stream(len(provider_inputs), phase="final_answer"),
        )

    async with mock_client(provider) as client:
        server = Server(
            store=store,
            agent=Agent[AgentContext[RequestContext]](
                name="Synthetic",
                model=OpenAIResponsesModel("gpt-6-luna", client),
                model_settings=ModelSettings(store=False),
                output_guardrails=[approve],
            ),
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
            prepare_user_message=prepare_user_message,
        )
        create = create_thread()
        first = await server.process(create, DEFAULT_CONTEXT)
        assert isinstance(first, StreamingResult)
        assert first.thread_id is not None
        thread_id = first.thread_id
        async with first:
            assert [event async for event in first]

        def add_message(text: str) -> ThreadsAddUserMessageReq:
            return ThreadsAddUserMessageReq(
                params=ThreadAddUserMessageParams(
                    thread_id=thread_id,
                    input=create.params.input.model_copy(
                        update={"content": [UserMessageTextContent(text=text)]}
                    ),
                )
            )

        with pytest.raises(InvalidOperationError, match="Message declined"):
            await server.process(add_message(rejected_text), DEFAULT_CONTEXT)
        assert len(provider_inputs) == 1
        next_stream = await server.process(
            add_message("Accepted follow-up"), DEFAULT_CONTEXT
        )
        assert isinstance(next_stream, StreamingResult)
        async with next_stream:
            assert [event async for event in next_stream]

    assert len(provider_inputs) == 2
    assert [item.get("role") for item in provider_inputs[1]].count("user") == 2
    assert "Hello" in json.dumps(provider_inputs[1])
    assert "Accepted follow-up" in json.dumps(provider_inputs[1])
    assert rejected_text not in json.dumps(provider_inputs)
    page = await store.load_thread_items(thread_id, None, 20, "asc", DEFAULT_CONTEXT)
    assert [
        part.text
        for item in page.data
        if isinstance(item, UserMessageItem)
        for part in item.content
        if isinstance(part, UserMessageTextContent)
    ] == ["Hello", "Accepted follow-up"]


@pytest.mark.parametrize(
    "decision", ["pass", "reject", "error", "public_error", "disconnect", "no_check"]
)
async def test_reviewed_text_releases_only_approved_final_reply(
    tmp_path: Path,
    decision: Literal[
        "pass", "reject", "error", "public_error", "disconnect", "no_check"
    ],
):
    reviewing = asyncio.Event()
    allow_verdict = asyncio.Event()
    cancelled = asyncio.Event()
    sent: list[ThreadStreamEvent] = []

    @output_guardrail
    async def review(
        _context: RunContextWrapper[AgentContext], _agent: Agent, output: str
    ) -> GuardrailFunctionOutput:
        assert output == "Example reply"
        reviewing.set()
        try:
            await allow_verdict.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        if decision == "error":
            raise RuntimeError("Synthetic review failed")
        if decision == "public_error":
            raise CustomStreamError(f"Could not verify {output}", allow_retry=False)
        return GuardrailFunctionOutput(
            output_info=None, tripwire_triggered=decision == "reject"
        )

    def respond_from_provider(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=responses_stream(1, phase="final_answer"),
        )

    async with mock_client(respond_from_provider) as client:
        agent = Agent(
            name="Writer",
            model=OpenAIResponsesModel("gpt-6-luna", client),
            model_settings=ModelSettings(store=False),
            output_guardrails=[] if decision == "no_check" else [review],
        )

        server = make_reviewed_server(tmp_path, agent)
        stream = await server.open_stream(create_thread())

        async def consume() -> None:
            async with aclosing(stream):
                async for event in stream:
                    sent.append(event)

        async def reload_replies() -> list[AssistantMessageItem]:
            assert stream.thread_id is not None
            loaded = await server.process(
                ThreadsGetByIdReq(
                    params=ThreadGetByIdParams(thread_id=stream.thread_id)
                ),
                DEFAULT_CONTEXT,
            )
            assert isinstance(loaded, Thread)
            assert b"Unreviewed progress" not in encode_message(loaded)
            return [
                item
                for item in loaded.items.data
                if isinstance(item, AssistantMessageItem)
            ]

        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            consumer = tasks.create_task(consume())
            if decision != "no_check":
                await reviewing.wait()
                assert await reload_replies() == []
                assert not any(
                    b"Example reply" in encode_message(event) for event in sent
                )
                if decision == "disconnect":
                    consumer.cancel()
                else:
                    allow_verdict.set()

        replies = await reload_replies()
        assert not any(
            b"Unreviewed progress" in encode_message(event) for event in sent
        )
        candidate_events = [
            event for event in sent if b"Example reply" in encode_message(event)
        ]
        ((_, outcome, _),) = server.finished
        if decision == "pass":
            (reply,) = replies
            assert reply.id != "msg_1"
            assert reply.phase == "final_answer"
            assert b'"phase"' not in encode_message(ThreadItemDoneEvent(item=reply))
            assert [part.text for part in reply.content] == ["Example reply"]
            # The model's citation metadata was not included in the reviewed final string.
            assert reply.content[0].annotations == []
            assert candidate_events == [ThreadItemDoneEvent(item=reply)]
            assert outcome is TurnOutcome.COMPLETED
        else:
            assert candidate_events == []
            assert replies == []
            if decision == "public_error":
                assert sent[-1] == ErrorEvent(
                    code=ErrorCode.STREAM_ERROR, allow_retry=False
                )
            if decision == "disconnect":
                assert cancelled.is_set()
                assert outcome is TurnOutcome.CANCELLED
            else:
                assert any(isinstance(event, ErrorEvent) for event in sent)
                assert outcome is TurnOutcome.FAILED


@pytest.mark.parametrize(
    ("initial_phase", "final_phase", "expected_phase"),
    [
        ("final_answer", None, "final_answer"),
        ("commentary", "final_answer", "final_answer"),
        ("commentary", None, None),
    ],
)
async def test_reviewed_text_preserves_its_provider_message_phase(
    tmp_path: Path,
    initial_phase: AssistantMessagePhase,
    final_phase: AssistantMessagePhase | None,
    expected_phase: AssistantMessagePhase | None,
):
    @output_guardrail
    async def approve(_context, _agent, output: str) -> GuardrailFunctionOutput:
        assert output == "Example reply"
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    payload = responses_stream(1, initial_phase=initial_phase, phase=final_phase)
    async with mock_client(
        lambda _: httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=payload,
        )
    ) as client:
        server = make_reviewed_server(
            tmp_path,
            Agent(
                name="Writer",
                model=OpenAIResponsesModel("gpt-6-luna", client),
                output_guardrails=[approve],
            ),
        )
        await server.consume(create_thread())
    ((_, outcome, saved),) = server.finished
    assert outcome is TurnOutcome.COMPLETED
    (reply,) = [item for item in saved if isinstance(item, AssistantMessageItem)]
    assert reply.phase == expected_phase
    assert reply.id != "msg_1"
    assert [part.text for part in reply.content] == ["Example reply"]


@pytest.mark.parametrize("finish", ["multi_step", "browser_handoff", "tool_output"])
async def test_reviewed_text_withholds_intermediate_model_items_and_browser_tools(
    tmp_path: Path, finish: Literal["multi_step", "browser_handoff", "tool_output"]
):
    @function_tool
    async def client_read(ctx: ToolContext[AgentContext], source: str) -> str:
        """Read a selection."""
        if finish == "browser_handoff":
            ctx.context.request_client_tool(
                ctx, name="read", arguments={"source": source}
            )
        return "Selection"

    @function_tool
    async def server_lookup() -> str:
        """Look up a record."""
        return "Record"

    reviewed_outputs: list[str] = []

    @output_guardrail
    async def approve(_context, _agent, output: str) -> GuardrailFunctionOutput:
        reviewed_outputs.append(output)
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    if finish == "tool_output":
        # Give the model and terminal tool identical text to exercise output ownership.
        tool_payload = client_tool_stream(
            "responses",
            1,
            '{"source":"model"}',
            message_text="Selection",
            message_phase="final_answer",
        )
    else:
        tool_payload = client_tool_stream("responses", 1, '{"source":"model"}')
    payloads = iter([tool_payload, responses_stream(2)])

    def provider(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, text=next(payloads)
        )

    async with mock_client(provider) as client:
        agent = Agent(
            name="Tool example",
            model=OpenAIResponsesModel("gpt-6-luna", client),
            tools=[client_read, server_lookup],
            output_guardrails=[approve],
            tool_use_behavior=StopAtTools(stop_at_tool_names=["client_read"])
            if finish != "multi_step"
            else "run_llm_again",
        )

        server = make_reviewed_server(tmp_path, agent)
        sent = await server.consume(create_thread())
    assert reviewed_outputs == [
        "Example reply" if finish == "multi_step" else "Selection"
    ]
    ((turn, outcome, _),) = server.finished
    loaded = await server.process(
        ThreadsGetByIdReq(params=ThreadGetByIdParams(thread_id=turn.thread.id)),
        DEFAULT_CONTEXT,
    )
    assert isinstance(loaded, Thread)
    assert all(
        item.type in ("user_message", "assistant_message") for item in loaded.items.data
    )
    for public in [*sent, loaded]:
        encoded = encode_message(public)
        for private in (
            b"msg_commentary_1",
            b"check the selection",
            b"synthetic-opaque-reasoning",
            b"client_tool_call",
        ):
            assert private not in encoded
    replies = [
        item for item in loaded.items.data if isinstance(item, AssistantMessageItem)
    ]
    if finish == "browser_handoff":
        assert replies == []
        assert outcome is TurnOutcome.FAILED
    elif finish == "tool_output":
        (reply,) = replies
        assert reply.phase is None
        assert [part.text for part in reply.content] == ["Selection"]
        assert outcome is TurnOutcome.COMPLETED
    else:
        (reply,) = replies
        assert reply.id != "msg_2"
        assert reply.content[0].text == "Example reply"
        assert outcome is TurnOutcome.COMPLETED


async def test_review_applies_to_agent_text_after_tools_and_skips_app_replies(
    tmp_path: Path,
):
    operations = []

    @function_tool
    async def record_receipt() -> str:
        """Record a synthetic receipt."""
        operations.append("tool")
        return "Recorded"

    @output_guardrail
    async def decline(_ctx, _agent, output: str):
        operations.append(output)
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=True)

    async def acknowledge(turn):
        yield TextReply("App acknowledgement")

    model = ScriptedModel([
        [function_call("record_receipt", {}, call_id="call_record")],
        [assistant_message("Agent candidate")],
    ])
    server = Server(
        Agent(
            name="Writer",
            model=model,
            tools=[record_receipt],
            output_guardrails=[decline],
        ),
        store=SQLiteStore(tmp_path / "review.sqlite"),
        delivery="reviewed_text",
        stream_actions={"acknowledge": acknowledge},
        run_config=RunConfig(tracing_disabled=True),
    )
    first = await server.process(create_thread(), DEFAULT_CONTEXT)
    assert isinstance(first, StreamingResult) and first.thread_id
    events = [event async for event in first]
    assert first.final_state is TurnState.FAILED
    assert any(isinstance(event, ErrorEvent) for event in events)
    assert all(b"Agent candidate" not in encode_message(event) for event in events)

    action = await server.execute(
        StreamWidgetAction(
            thread_id=first.thread_id, action=IncomingAction(type="acknowledge")
        ),
        DEFAULT_CONTEXT,
    )
    assert isinstance(action, StreamingResult)
    replies = [
        event.item.content[0].text
        async for event in action
        if isinstance(event, ThreadItemDoneEvent)
        and isinstance(event.item, AssistantMessageItem)
    ]
    assert replies == ["App acknowledgement"]
    assert action.final_state is TurnState.COMPLETED
    assert operations == ["tool", "Agent candidate"]
    assert len(model.calls) == 2


async def test_asgi_24_disconnect_during_output_review_allows_next_turn(tmp_path: Path):
    reviewing = asyncio.Event()
    guard_cancelled = asyncio.Event()
    reviewed: list[str] = []

    @output_guardrail
    async def review(_context, _agent, output: str) -> GuardrailFunctionOutput:
        reviewed.append(output)
        if output == "Unreviewed reply":
            reviewing.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                guard_cancelled.set()
                raise
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    def provider(request: httpx2.Request) -> httpx2.Response:
        if b"Continue" in request.content:
            payload = responses_stream(2).replace("Example reply", "Reviewed reply")
        else:
            payload = responses_stream(1).replace("Example reply", "Unreviewed reply")
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, text=payload
        )

    create = create_thread()
    request_body = create.model_dump_json().encode()
    initial_events: list[ThreadStreamEvent] = []

    async def receive() -> Message:
        nonlocal request_body
        if request_body:
            body, request_body = request_body, b""
            return {"type": "http.request", "body": body}
        # The provider has finished. No further writes can discover this disconnect.
        await reviewing.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message.get("body"):
            initial_events.append(decode_event(message["body"]))

    async with asyncio.timeout(5), mock_client(provider) as client:
        server = make_reviewed_server(
            tmp_path,
            Agent(
                name="Writer",
                model=OpenAIResponsesModel("gpt-6-luna", client),
                output_guardrails=[review],
            ),
        )
        app = FastAPI()

        @app.post("/chatkit")
        async def chatkit(request: Request):
            return await process_request(server, request, DEFAULT_CONTEXT)

        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "method": "POST",
            "path": "/chatkit",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
        }
        await app(scope, receive, send)
        assert guard_cancelled.is_set()
        assert [outcome for _, outcome, _ in server.finished] == [TurnOutcome.CANCELLED]
        assert all(
            b"Unreviewed reply" not in encode_message(event) for event in initial_events
        )
        (thread_id,) = [
            event.thread.id
            for event in initial_events
            if isinstance(event, ThreadCreatedEvent)
        ]
        reload = ThreadsGetByIdReq(params=ThreadGetByIdParams(thread_id=thread_id))
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as browser:

            async def reload_thread() -> Thread:
                response = await browser.post(
                    "/chatkit", json=reload.model_dump(mode="json")
                )
                response.raise_for_status()
                assert b"Unreviewed reply" not in response.content
                return Thread.model_validate_json(response.content)

            loaded = await reload_thread()
            assert [item.type for item in loaded.items.data] == ["user_message"]
            followup = ThreadsAddUserMessageReq(
                params=ThreadAddUserMessageParams(
                    thread_id=thread_id,
                    input=create.params.input.model_copy(
                        update={"content": [UserMessageTextContent(text="Continue")]}
                    ),
                )
            )
            next_turn = await browser.post(
                "/chatkit", json=followup.model_dump(mode="json")
            )
            next_turn.raise_for_status()
            next_events = [
                decode_event(frame)
                for frame in next_turn.content.split(b"\n\n")
                if frame
            ]
            (reply,) = [
                event.item
                for event in next_events
                if isinstance(event, ThreadItemDoneEvent)
                and isinstance(event.item, AssistantMessageItem)
            ]
            assert reply.id != "msg_2"
            assert [part.text for part in reply.content] == ["Reviewed reply"]
            loaded = await reload_thread()
            assert [
                item
                for item in loaded.items.data
                if isinstance(item, AssistantMessageItem)
            ] == [reply]
        assert reviewed == ["Unreviewed reply", "Reviewed reply"]
        assert [outcome for _, outcome, _ in server.finished] == [
            TurnOutcome.CANCELLED,
            TurnOutcome.COMPLETED,
        ]


@pytest.mark.parametrize("delivery", ["streaming", "reviewed_text"])
async def test_reused_native_message_id_produces_distinct_saved_replies(
    tmp_path, delivery
):
    from agents.testing import ScriptedModel, assistant_message

    from turnspan.operations import AddUserMessage, CreateThread

    @output_guardrail
    async def accept(_context, _agent, _output):
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    path = tmp_path / "replies.db"
    config = RunConfig(tracing_disabled=True)
    thread_id = ""
    message_ids = set()
    for text in ("one", "two"):
        agent = Agent(
            name="example",
            model=ScriptedModel([
                [assistant_message(text, item_id="repeated-native-id")]
            ]),
            output_guardrails=[accept],
        )
        server = Server(
            agent, store=SQLiteStore(path), run_config=config, delivery=delivery
        )
        message = UserMessageInput(
            content=[UserMessageTextContent(text=text)],
            attachments=[],
            inference_options=InferenceOptions(),
        )
        operation = (
            AddUserMessage(thread_id=thread_id, input=message)
            if thread_id
            else CreateThread(input=message)
        )
        stream = await server.execute(operation, DEFAULT_CONTEXT)
        assert isinstance(stream, StreamingResult)
        assert stream.thread_id is not None
        thread_id = stream.thread_id
        events = [event async for event in stream]
        (reply,) = [
            event.item
            for event in events
            if isinstance(event, ThreadItemDoneEvent)
            and isinstance(event.item, AssistantMessageItem)
        ]
        assert reply.id != "repeated-native-id"
        assert reply.content[0].text == text
        message_ids.add(reply.id)
    assert len(message_ids) == 2
    history = await SQLiteStore(path).load_thread_items(
        thread_id, None, 20, "asc", DEFAULT_CONTEXT
    )
    assert {
        item.id for item in history.data if isinstance(item, AssistantMessageItem)
    } == message_ids
