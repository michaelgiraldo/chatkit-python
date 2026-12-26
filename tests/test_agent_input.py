import json
from dataclasses import replace
from datetime import datetime

import pytest
from openai.types.responses import (
    ResponseInputTextContentParam,
)
from pydantic import JsonValue

from turnspan._openai_continuation import prepare_client_tool_run
from turnspan.agent_input import (
    InputConverter,
)
from turnspan.errors import InvalidOperationError
from turnspan.memory import ModelHistory
from turnspan.models import (
    ClientToolCallItem,
    InferenceOptions,
    StructuredInputAnswer,
    StructuredInputFreeform,
    StructuredInputItem,
    StructuredInputMultipleChoice,
    StructuredInputMultipleChoiceOption,
    UserMessageItem,
    UserMessageTagContent,
    UserMessageTextContent,
)
from turnspan.turns import (
    ClientToolContinuation,
    ClientToolInvocation,
    ClientToolTurn,
)

_THREAD_ID = "123"


async def test_converter_passes_quoted_text_with_the_current_message():
    item = UserMessageItem(
        id="message",
        thread_id=_THREAD_ID,
        created_at=datetime.now(),
        content=[UserMessageTextContent(text="What does this mean?")],
        quoted_text="Quoted text",
        inference_options=InferenceOptions(),
    )
    inputs = await InputConverter().convert(item)
    assert len(inputs) == 2
    assert "What does this mean?" in str(inputs[0])
    assert "Quoted text" in str(inputs[1])


async def test_input_item_converter_user_input_with_tags():
    class MyInputConverter(InputConverter):
        async def tag_to_message_content(self, tag):
            return ResponseInputTextContentParam(
                type="input_text", text=tag.text + " " + tag.data["key"]
            )

    items = [
        UserMessageItem(
            id="123",
            content=[
                UserMessageTagContent(
                    text="Hello!", type="input_tag", id="hello", data={"key": "value"}
                )
            ],
            attachments=[],
            inference_options=InferenceOptions(),
            thread_id=_THREAD_ID,
            created_at=datetime.now(),
        )
    ]
    items = await MyInputConverter().convert(items[0])

    assert len(items) == 2
    assert items[0] == {
        "content": [
            {
                "text": "@Hello!",
                "type": "input_text",
            },
        ],
        "role": "user",
        "type": "message",
    }
    assert items[1] == {
        "content": [
            {
                "text": "# User-provided context for @-mentions\n- When referencing resolved entities, use their canonical names **without** '@'.\n"
                + "- The '@' form appears only in user text and should not be echoed.",
                "type": "input_text",
            },
            {
                "text": "Hello! value",
                "type": "input_text",
            },
        ],
        "role": "user",
        "type": "message",
    }


async def test_mentions_with_the_same_label_resolve_their_own_ids():
    looked_up = []

    class Entities(InputConverter):
        async def tag_to_message_content(self, tag):
            looked_up.append(tag.id)
            return ResponseInputTextContentParam(type="input_text", text=tag.id)

    message = UserMessageItem(
        id="message",
        thread_id=_THREAD_ID,
        created_at=datetime.now(),
        content=[
            UserMessageTagContent(text="Same label", id=id, data={})
            for id in ("entity-a", "entity-b", "entity-a")
        ],
        inference_options=InferenceOptions(),
    )
    await Entities().convert(message)
    assert looked_up == ["entity-a", "entity-b"]


async def test_input_item_converter_user_input_with_tags_throws_by_default():
    items = [
        UserMessageItem(
            id="123",
            content=[
                UserMessageTagContent(
                    text="Hello!", type="input_tag", id="hello", data={}
                )
            ],
            attachments=[],
            inference_options=InferenceOptions(),
            thread_id=_THREAD_ID,
            created_at=datetime.now(),
        )
    ]

    with pytest.raises(NotImplementedError):
        await InputConverter().convert(items[0])


def test_client_tool_continuation_requires_matching_completed_call():
    call = ClientToolCallItem(
        id="tc_example",
        thread_id=_THREAD_ID,
        created_at=datetime.now(),
        name="browser_tool",
        arguments={"browser_only": True},
    )
    invocation = ClientToolInvocation(
        item_id=call.id, thread_id=_THREAD_ID, turn_id="origin", call_id="call_example"
    )
    turn = ClientToolTurn(call, invocation)
    with pytest.raises(ValueError, match="Complete"):
        prepare_client_tool_run(turn)

    completed = call.model_copy(update={"status": "completed", "output": None})
    turn = ClientToolTurn(
        completed, invocation.model_copy(update={"continuation_turn_id": "callback"})
    )
    with pytest.raises(ValueError, match="must match"):
        prepare_client_tool_run(
            replace(turn, tool_call=completed.model_copy(update={"id": "other"}))
        )
    with pytest.raises(ValueError, match="no captured native model continuation"):
        prepare_client_tool_run(turn)


def _callback(saved: ClientToolContinuation) -> ClientToolTurn:
    return ClientToolTurn(
        ClientToolCallItem(
            id="tc_example",
            thread_id=_THREAD_ID,
            created_at=datetime.now(),
            name="browser_tool",
            arguments={},
            status="completed",
            output=None,
        ),
        ClientToolInvocation(
            item_id="tc_example",
            thread_id=_THREAD_ID,
            turn_id="origin",
            call_id="browser",
            continuation_turn_id="callback",
            model_continuation=saved,
        ),
    )


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("provider", [False, True])
def test_client_tool_replaces_only_the_latest_deferred_output(
    version: int, provider: bool
):
    call: dict[str, JsonValue] = {"type": "function_call", "call_id": "browser"}
    deferred: dict[str, JsonValue] = {
        "type": "function_call_output",
        "call_id": "browser",
        "output": "None",
    }
    sibling: dict[str, JsonValue] = {
        **deferred,
        "call_id": "server",
        "output": "server result",
    }
    history = ModelHistory(
        items=[
            call,
            {**deferred, "output": "previous result"},
            call,
            {**call, "call_id": "server"},
            sibling,
            deferred,
        ]
    )
    route: dict[str, object] = {"type": "local"}
    if provider:
        route = {"type": "responses", "response_id": "resp_example"}
        if version == 2:
            route["call_ids"] = ["server", "browser"]
    if version == 1:
        route["items"] = [sibling, deferred] if provider else history.items
    saved = ClientToolContinuation(
        adapter="openai.responses",
        version=version,
        payload=json.dumps(route),
        exchange=history,
    )
    turn = _callback(saved)
    if version == 1:
        with pytest.raises(ValueError, match="Unsupported"):
            prepare_client_tool_run(turn)
        return
    before = saved.model_dump_json()
    resolved = {**deferred, "output": "null"}
    for _ in range(2):
        exchange, native = prepare_client_tool_run(turn)
        assert exchange.items == [*history.items[:-1], resolved]
        if provider:
            assert native == {
                "input": [sibling, resolved],
                "previous_response_id": "resp_example",
            }
        else:
            assert native is None
        exchange.items[-1]["output"] = "caller changed its copy"
        assert saved.model_dump_json() == before


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"adapter": "example.provider"}, "Unsupported"),
        ({"version": 3}, "Unsupported"),
        ({"payload": "private-invalid-payload"}, "Invalid OpenAI"),
        ({"payload": '{"type":"local","items":[]}'}, "Invalid OpenAI"),
        (
            {
                "version": 1,
                "payload": '{"type":"responses","response_id":"resp_1","items":[{}]}',
            },
            "Unsupported",
        ),
        (
            {
                "payload": '{"type":"responses","response_id":"__fake_id__","call_ids":["browser"]}'
            },
            "Invalid Responses parent",
        ),
        (
            {
                "payload": '{"type":"responses","response_id":"resp_2","call_ids":["browser"]}'
            },
            "Invalid Responses parent",
        ),
        (
            {
                "payload": '{"type":"responses","response_id":"resp_1","call_ids":["other"]}'
            },
            "do not match",
        ),
        (
            {
                "payload": '{"type":"responses","response_id":"resp_1","call_ids":["browser","browser"]}'
            },
            "do not match",
        ),
        (
            {
                "payload": '{"type":"responses","response_id":"resp_1","call_ids":["browser","other"]}'
            },
            "missing",
        ),
    ],
)
def test_client_tool_rejects_invalid_routes(fields: dict, message: str):
    saved = ClientToolContinuation(
        adapter="openai.responses",
        version=2,
        payload='{"type":"local"}',
        exchange=ModelHistory(
            response_id="resp_1",
            items=[
                {"type": "function_call", "call_id": "browser"},
                {
                    "type": "function_call_output",
                    "call_id": "browser",
                    "output": "None",
                },
            ],
        ),
    )
    with pytest.raises(ValueError, match=message) as error:
        prepare_client_tool_run(_callback(saved.model_copy(update=fields)))
    assert "private-invalid-payload" not in str(error.value)


def test_client_tool_requires_one_call_and_output_in_the_saved_exchange():
    saved = ClientToolContinuation(
        adapter="openai.responses", version=2, payload='{"type":"local"}'
    )
    with pytest.raises(InvalidOperationError, match="predates"):
        prepare_client_tool_run(_callback(saved))
    call = {"type": "function_call", "call_id": "browser"}
    output = {"type": "function_call_output", "call_id": "browser", "output": "None"}
    for items, message in [
        ([output], "missing"),
        ([call], "one output"),
        ([output, call], "one output"),
        ([call, output, output], "one output"),
        ([call, {**output, "output": None}], "invalid function output"),
    ]:
        with pytest.raises(ValueError, match=message):
            prepare_client_tool_run(
                _callback(
                    saved.model_copy(update={"exchange": ModelHistory(items=items)})
                )
            )


async def test_input_item_converter_with_structured_input():
    items = [
        StructuredInputItem(
            id="si_123",
            thread_id=_THREAD_ID,
            created_at=datetime.now(),
            status="answered",
            inputs=[
                StructuredInputMultipleChoice(
                    id="subject",
                    question="Which subject is this lesson for?",
                    options=[
                        StructuredInputMultipleChoiceOption(value="Math"),
                        StructuredInputMultipleChoiceOption(value="Science"),
                    ],
                    answer=StructuredInputAnswer(values=["Math"]),
                ),
                StructuredInputFreeform(
                    id="details",
                    question="Anything else to know?",
                    answer=StructuredInputAnswer(skipped=True),
                ),
            ],
        )
    ]

    input_items = await InputConverter().convert(items[0])
    assert len(input_items) == 1
    assert input_items[0] == {
        "content": [
            {
                "text": "A structured input request was displayed to the user with the following status: answered\n<StructuredInput>\n- Which subject is this lesson for?: Math\n- Anything else to know?: skipped\n</StructuredInput>",
                "type": "input_text",
            },
        ],
        "role": "user",
        "type": "message",
    }
