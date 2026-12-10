"""Private codec for continuations with native OpenAI model input."""

import json
from typing import Annotated, Literal, NotRequired, TypedDict, cast

from openai.types.responses import ResponseInputItemParam
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
)

from .turns import ClientToolContinuation, ClientToolTurn

_ADAPTER = "openai.responses"
_VERSION = 1


class LocalContinuation(BaseModel):
    """The full model input to replay after the client tool returns."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["local"] = "local"
    items: list[dict[str, JsonValue]]


class ResponsesContinuation(BaseModel):
    """Function outputs and the preceding provider-managed response."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["responses"] = "responses"
    response_id: str = Field(min_length=1)
    items: list[dict[str, JsonValue]]


type OpenAIContinuation = Annotated[
    LocalContinuation | ResponsesContinuation, Field(discriminator="type")
]

_CONTINUATION = TypeAdapter[OpenAIContinuation](OpenAIContinuation)


def encode_continuation(value: OpenAIContinuation) -> ClientToolContinuation:
    return ClientToolContinuation(
        adapter=_ADAPTER, version=_VERSION, payload=value.model_dump_json()
    )


def decode_continuation(value: ClientToolContinuation) -> OpenAIContinuation:
    if value.adapter != _ADAPTER or value.version != _VERSION:
        raise ValueError("Unsupported OpenAI client tool continuation format.")
    try:
        return _CONTINUATION.validate_json(value.payload, strict=True)
    except ValidationError:
        raise ValueError("Invalid OpenAI client tool continuation payload.") from None


class ClientToolRunInput(TypedDict):
    """Native model input and its optional provider context."""

    input: list[ResponseInputItemParam]
    previous_response_id: NotRequired[str]


def prepare_client_tool_run(
    turn: ClientToolTurn,
) -> ClientToolRunInput:
    """Reapply the resolved browser output to its private SDK continuation."""
    item = turn.tool_call
    invocation = turn.invocation
    if item.status != "completed" or invocation.continuation_turn_id is None:
        raise ValueError("Complete the client tool before preparing its continuation")
    if (item.id, item.thread_id) != (invocation.item_id, invocation.thread_id):
        raise ValueError("The client tool result and private invocation must match")
    if invocation.model_continuation is None:
        raise ValueError("This client tool has no captured native model continuation")

    continuation = decode_continuation(invocation.model_continuation)
    items = continuation.items
    _apply_browser_output(items, invocation.call_id, item.output)
    native_input = cast(list[ResponseInputItemParam], items)
    if isinstance(continuation, ResponsesContinuation):
        return {"input": native_input, "previous_response_id": continuation.response_id}
    return {"input": native_input}


def _apply_browser_output(items: list[dict], call_id: str, output: object) -> None:
    # Provider call IDs can be reused across model steps. Match the output
    # after the most recent call; an outputs-only continuation has no call.
    start = next(
        (
            index + 1
            for index in range(len(items) - 1, -1, -1)
            if items[index].get("type") == "function_call"
            and items[index].get("call_id") == call_id
        ),
        0,
    )
    matches = [
        item
        for item in items[start:]
        if item.get("type") == "function_call_output" and item.get("call_id") == call_id
    ]
    if len(matches) != 1:
        raise ValueError(
            "The model continuation must contain exactly one matching output"
        )
    matches[0]["output"] = json.dumps(output, allow_nan=False)
