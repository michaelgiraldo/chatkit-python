from dataclasses import replace
from datetime import datetime

import pytest
from openai.types.responses import (
    ResponseInputTextContentParam,
)
from pydantic import JsonValue

from turnspan._openai_continuation import (
    LocalContinuation,
    ResponsesContinuation,
    encode_continuation,
    prepare_client_tool_run,
)
from turnspan.agent_input import (
    InputConverter,
)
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


def test_client_tool_continuation_replaces_only_the_deferred_output():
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

    deferred: dict[str, JsonValue] = {
        "type": "function_call_output",
        "call_id": invocation.call_id,
        "output": "None",
    }
    sibling: dict[str, JsonValue] = {
        "type": "function_call_output",
        "call_id": "call_sibling",
        "output": "server result",
    }
    continuation = encode_continuation(LocalContinuation(items=[sibling, deferred]))
    turn = replace(
        turn,
        invocation=turn.invocation.model_copy(
            update={"model_continuation": continuation}
        ),
    )
    expected = [sibling, {**deferred, "output": "null"}]
    assert prepare_client_tool_run(turn) == {"input": expected}
    assert prepare_client_tool_run(turn) == {"input": expected}

    response = encode_continuation(
        ResponsesContinuation(response_id="resp_example", items=[sibling, deferred])
    )
    response_turn = replace(
        turn,
        invocation=turn.invocation.model_copy(update={"model_continuation": response}),
    )
    assert prepare_client_tool_run(response_turn) == {
        "input": expected,
        "previous_response_id": "resp_example",
    }

    for fields in ({"adapter": "example.provider"}, {"version": 2}):
        unsupported = response.model_copy(update=fields)
        unsupported_turn = replace(
            turn,
            invocation=turn.invocation.model_copy(
                update={"model_continuation": unsupported}
            ),
        )
        with pytest.raises(
            ValueError, match="Unsupported OpenAI client tool continuation format"
        ):
            prepare_client_tool_run(unsupported_turn)

    corrupt = response.model_copy(update={"payload": "private-invalid-payload"})
    corrupt_turn = replace(
        turn,
        invocation=turn.invocation.model_copy(update={"model_continuation": corrupt}),
    )
    with pytest.raises(
        ValueError, match="Invalid OpenAI client tool continuation payload"
    ) as error:
        prepare_client_tool_run(corrupt_turn)
    assert "private-invalid-payload" not in str(error.value)

    for invalid_items in ([sibling], [deferred, deferred]):
        invalid = turn.invocation.model_copy(
            update={
                "model_continuation": encode_continuation(
                    LocalContinuation(items=invalid_items)
                )
            }
        )
        with pytest.raises(ValueError, match="exactly one matching output"):
            prepare_client_tool_run(replace(turn, invocation=invalid))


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
