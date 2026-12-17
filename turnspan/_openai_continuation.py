"""Persist a browser callback's routing metadata beside its native exchange."""

import json
from typing import Annotated, Literal, NotRequired, TypedDict, cast

from agents import RunResultStreaming
from openai.types.responses import ResponseFunctionToolCall, ResponseInputItemParam
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
)

from ._agent_output import _CHAT_COMPLETIONS_PLACEHOLDER_ID
from .agents import _ClientToolRequest
from .errors import InvalidOperationError
from .memory import ModelHistory
from .turns import ClientToolContinuation, ClientToolTurn

_ADAPTER = "openai.responses"
_VERSION = 2

type _Item = dict[str, JsonValue]


class _Local(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    type: Literal["local"] = "local"


class _Responses(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    type: Literal["responses"] = "responses"
    response_id: str = Field(min_length=1)
    call_ids: list[str] = Field(min_length=1)


# Turnspan 16 stored a full replay or the provider outputs in the payload.
# Read those records in place. Only the exchange owns model items in v2.
class _LegacyLocal(_Local):
    items: list[_Item]


class _LegacyResponses(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    type: Literal["responses"]
    response_id: str = Field(min_length=1)
    items: list[_Item]


_ROUTE = TypeAdapter(Annotated[_Local | _Responses, Field(discriminator="type")])
_LEGACY = TypeAdapter(
    Annotated[_LegacyLocal | _LegacyResponses, Field(discriminator="type")]
)


class ClientToolRunInput(TypedDict):
    """Native model input and its optional provider context."""

    input: list[ResponseInputItemParam]
    previous_response_id: NotRequired[str]


def _outputs(
    items: list[_Item],
    call_ids: set[str],
    *,
    originals: list[ResponseFunctionToolCall] | None = None,
) -> dict[str, _Item]:
    """Index outputs in replay order, keeping only the last use of each ID."""
    latest: dict[str, _Item] = {}
    outputs: dict[str, _Item] = {}
    duplicates: set[str] = set()
    for item in items:
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or call_id not in call_ids:
            continue
        if item.get("type") == "function_call":
            latest[call_id] = item
            outputs.pop(call_id, None)
            duplicates.discard(call_id)
        elif item.get("type") == "function_call_output":
            if not isinstance(item.get("output"), (str, list)):
                raise ValueError("The Agents SDK provided an invalid function output.")
            if call_id in outputs:
                duplicates.add(call_id)
            outputs[call_id] = item
    for call in originals or ():
        item = latest.get(call.call_id)
        if item is None or (
            item.get("name"),
            item.get("arguments"),
            item.get("namespace"),
        ) != (call.name, call.arguments, call.namespace):
            raise ValueError(
                "The Agents SDK did not preserve the original browser function call."
            )

    if latest.keys() != call_ids:
        raise ValueError("A pending function call is missing from the saved exchange.")
    if duplicates or outputs.keys() != call_ids:
        raise ValueError(
            "The model continuation must contain exactly one output for each pending function call."
        )
    return outputs


def capture_continuation(
    request: _ClientToolRequest, result: RunResultStreaming, exchange: ModelHistory
) -> ClientToolContinuation:
    """Validate the final model step against the exchange that will be resumed."""
    if not result.is_complete or not result.raw_responses or result.interruptions:
        raise ValueError("The Agents SDK run did not finish on the browser tool call.")

    calls = [
        item
        for item in result.raw_responses[-1].output
        if isinstance(item, ResponseFunctionToolCall)
    ]
    call_ids = {item.call_id for item in calls}
    if request.call_id not in call_ids or len(call_ids) != len(calls):
        raise ValueError("The browser tool must stop the Agents SDK run at its call.")

    outputs = _outputs(exchange.items, call_ids, originals=calls)
    route: _Local | _Responses
    if request.continuation == "responses":
        response_id = result.last_response_id
        if not response_id or response_id == _CHAT_COMPLETIONS_PLACEHOLDER_ID:
            raise ValueError(
                "Responses continuation requires a real OpenAI Responses response ID."
            )
        route = _Responses(response_id=response_id, call_ids=list(outputs))
    else:
        route = _Local()
    return ClientToolContinuation(
        adapter=_ADAPTER,
        version=_VERSION,
        payload=route.model_dump_json(),
        exchange=exchange,
    )


def _decode_route(saved: ClientToolContinuation, call_id: str) -> _Local | _Responses:
    if saved.adapter != _ADAPTER or saved.version not in (1, _VERSION):
        raise ValueError("Unsupported OpenAI client tool continuation format.")
    try:
        if saved.version == _VERSION:
            return _ROUTE.validate_json(saved.payload, strict=True)
        old = _LEGACY.validate_json(saved.payload, strict=True)
        if isinstance(old, _LegacyLocal):
            _outputs(old.items, {call_id})
            return _Local()
        ids: list[str] = []
        for item in old.items:
            key = item.get("call_id")
            if (
                item.get("type") != "function_call_output"
                or not isinstance(key, str)
                or not isinstance(item.get("output"), (str, list))
            ):
                raise ValueError("Invalid OpenAI client tool continuation payload.")
            ids.append(key)
        return _Responses(response_id=old.response_id, call_ids=ids)
    except ValidationError:
        raise ValueError("Invalid OpenAI client tool continuation payload.") from None


def prepare_client_tool_run(
    turn: ClientToolTurn,
) -> tuple[ModelHistory, ClientToolRunInput | None]:
    """Resolve the exchange once and optionally select the provider's output batch."""
    item = turn.tool_call
    invocation = turn.invocation
    if item.status != "completed" or invocation.continuation_turn_id is None:
        raise ValueError("Complete the client tool before preparing its continuation")
    if (item.id, item.thread_id) != (invocation.item_id, invocation.thread_id):
        raise ValueError("The client tool result and private invocation must match")
    saved = invocation.model_continuation
    if saved is None:
        raise ValueError("This client tool has no captured native model continuation")
    if saved.exchange is None:
        raise InvalidOperationError("This callback predates native model history.")

    call_id = invocation.call_id
    route = _decode_route(saved, call_id)
    ids = route.call_ids if isinstance(route, _Responses) else [call_id]
    if isinstance(route, _Responses) and (
        route.response_id == _CHAT_COMPLETIONS_PLACEHOLDER_ID
        or saved.exchange.response_id not in (None, route.response_id)
    ):
        raise ValueError("Invalid Responses parent for the browser callback.")
    if call_id not in ids or len(set(ids)) != len(ids) or not all(ids):
        raise ValueError(
            "The pending function calls do not match the browser callback."
        )

    # The saved invocation may be shared by retries or competing readers.
    exchange = saved.exchange.model_copy(deep=True)
    outputs = _outputs(exchange.items, set(ids))
    outputs[call_id]["output"] = json.dumps(item.output, allow_nan=False)
    if isinstance(route, _Local):
        return exchange, None
    return exchange, {
        "input": cast(list[ResponseInputItemParam], [outputs[key] for key in ids]),
        "previous_response_id": route.response_id,
    }
