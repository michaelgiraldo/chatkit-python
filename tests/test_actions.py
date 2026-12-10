import json
from datetime import UTC, datetime
from typing import Any, Literal

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FieldSerializationInfo,
    ValidationError,
    field_serializer,
    field_validator,
)

from turnspan.actions import Action, IncomingAction
from turnspan.events import ThreadItemDoneEvent
from turnspan.models import WidgetItem
from turnspan.protocol import encode_message
from turnspan.widgets import Button, Card

type SaveName = Literal["save"]
type AliasedSaveName = SaveName


class SavePayload(BaseModel):
    count: int = Field(gt=0, serialization_alias="itemCount")
    note: str | None = None


class InternalSavePayload(SavePayload):
    internal_note: str


class SaveAction(Action[AliasedSaveName, SavePayload]):
    model_config = ConfigDict(alias_generator=str.upper)

    @field_validator("payload")
    @classmethod
    def check_batch_size(cls, payload: SavePayload) -> SavePayload:
        if payload.count > 10:
            raise ValueError("Save at most ten items")
        return payload


class SerializedSaveAction(SaveAction):
    payload: SavePayload = Field(serialization_alias="browserArguments")

    @field_serializer("payload", when_used="json")
    def serialize_payload(
        self, payload: SavePayload, info: FieldSerializationInfo
    ) -> dict[str, int | str]:
        context = info.context or {}
        if context.get("browser_wire") and context.get("exclude_metadata"):
            return {"label": f"{payload.count} items"}
        return {"count": payload.count}


@pytest.mark.parametrize(
    "action",
    [
        Action[Literal["save"], None],
        Action[SaveName, None],
        Action[AliasedSaveName, None],
    ],
)
def test_create_infers_literal_names(action):
    config = action.create(None)

    assert config.type == "save"
    assert config.payload is None


@pytest.mark.parametrize(
    "action",
    [Action, Action[str, None], Action[Literal["save", "discard"], None]],
)
def test_create_rejects_ambiguous_action_names(action):
    with pytest.raises(TypeError, match="single literal string action type"):
        action.create(None)


def test_create_validates_and_preserves_payload_serialization():
    payload: Any = {"count": "2"}
    config = SaveAction.create(
        payload, handler="client", loading_behavior="none", streaming=False
    )

    assert config.payload == {"itemCount": 2}
    assert config.model_dump(mode="json", by_alias=True) == {
        "type": "save",
        "payload": {"itemCount": 2},
        "handler": "client",
        "loadingBehavior": "none",
        "streaming": False,
    }


@pytest.mark.parametrize(
    ("action", "payload", "expected"),
    [
        (
            SaveAction,
            InternalSavePayload(count=2, internal_note="example"),
            {"itemCount": 2},
        ),
        (SerializedSaveAction, SavePayload(count=2), {"label": "2 items"}),
    ],
)
def test_create_embeds_the_declared_browser_payload_in_widget_events(
    action, payload, expected
):
    config = action.create(payload)
    event = ThreadItemDoneEvent(
        item=WidgetItem(
            id="widget",
            thread_id="thread",
            created_at=datetime(2026, 12, 8, tzinfo=UTC),
            widget=Card(children=[Button(label="Save", onClickAction=config)]).build(),
        )
    )

    (button,) = json.loads(encode_message(event))["item"]["widget"]["children"]
    assert button["onClickAction"]["payload"] == expected
    assert config.payload == expected


@pytest.mark.parametrize(
    ("payload", "location", "error_type"),
    [
        ({"count": 0}, ("payload", "count"), "greater_than"),
        ({"count": 11}, ("payload",), "value_error"),
    ],
)
def test_create_rejects_invalid_payloads(payload, location, error_type):
    with pytest.raises(ValidationError) as error:
        SaveAction.create(payload)

    (issue,) = error.value.errors()
    assert issue["loc"] == location
    assert issue["type"] == error_type


def test_typed_action_requires_the_declared_payload():
    action = Action[Literal["save"], dict[str, int]]
    with pytest.raises(ValidationError) as error:
        action.model_validate({"type": "save"})

    (issue,) = error.value.errors()
    assert issue["loc"] == ("payload",)
    assert issue["type"] == "missing"
    assert action.create({"count": 1}).model_dump(exclude_defaults=True) == {
        "type": "save",
        "payload": {"count": 1},
    }


def test_payload_free_browser_action_and_explicit_empty_typed_payload():
    incoming = IncomingAction.model_validate({"type": "save"})
    typed = Action[Literal["save"], None](type="save", payload=None)
    assert (
        incoming.model_dump() == typed.model_dump() == {"type": "save", "payload": None}
    )


def test_incoming_browser_payload_remains_untyped():
    incoming = IncomingAction.model_validate({
        "type": "save",
        "payload": {"count": "2"},
    })

    assert incoming.payload == {"count": "2"}
