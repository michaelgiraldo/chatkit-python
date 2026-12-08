"""Private codec for continuations with native OpenAI model input."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
)

from .turns import ClientToolContinuation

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
