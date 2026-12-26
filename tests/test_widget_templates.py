import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from turnspan.models import WidgetItem
from turnspan.templates import WidgetTemplate
from turnspan.widget_models import WidgetRoot

_WIDGET_ASSETS = Path(__file__).with_name("assets") / "widgets"


@pytest.mark.parametrize("path_type", [str, Path])
def test_relative_widget_paths_use_working_directory(tmp_path, monkeypatch, path_type):
    path = tmp_path / "card.widget"
    path.write_text(
        json.dumps({
            "version": "1.0",
            "name": "Greeting",
            "template": '{"type":"Card","children":[{"type":"Text","value":"{{ greeting }}"}]}',
        }),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    widget = WidgetTemplate.from_file(path_type(path.name)).build({"greeting": "Hello"})

    assert widget.model_dump(mode="json") == {
        "type": "Card",
        "children": [{"type": "Text", "value": "Hello"}],
    }


@pytest.mark.parametrize(
    "widget_name, data",
    [
        ("list_view_no_data", None),
        ("card_no_data", None),
        (
            "list_view_with_data",
            {
                "items": [
                    {
                        "id": "blue",
                        "label": "Blue line",
                        "color": "blue-500",
                    },
                    {
                        "id": "orange",
                        "label": "Orange line",
                        "color": "orange-500",
                    },
                    {
                        "id": "purple",
                        "label": "Purple line",
                        "color": "purple-500",
                    },
                ],
            },
        ),
        (
            "card_with_data",
            {
                "channel": "#proj-chatkit",
                "time": "4:48 PM",
                "user": {
                    "image": "/pam.png",
                    "name": "Pam Beesly",
                },
            },
        ),
    ],
)
def test_widget_template_from_file(
    widget_name: str,
    data: dict[str, Any] | None,
):
    template = WidgetTemplate.from_file(_WIDGET_ASSETS / f"{widget_name}.widget")

    expected_widget_dict = json.loads(
        (_WIDGET_ASSETS / f"{widget_name}.json").read_text(encoding="utf-8")
    )

    widget = template.build(data)

    assert isinstance(widget, WidgetRoot)
    assert widget.model_dump(exclude_none=True) == expected_widget_dict


def test_widget_template_build_with_basic_root():
    template = WidgetTemplate.from_file(_WIDGET_ASSETS / "basic_root.widget")

    expected_widget_dict = json.loads(
        (_WIDGET_ASSETS / "basic_root.json").read_text(encoding="utf-8")
    )

    widget = template.build(
        {
            "name": "Harry Potter",
            "bio": "The boy who lived",
        },
    )

    assert isinstance(widget, WidgetRoot)
    assert widget.type == "Basic"
    assert widget.model_dump(exclude_none=True) == expected_widget_dict

    widget_item = WidgetItem(
        thread_id="1", widget=widget, id="1", created_at=datetime.now(UTC)
    )
    assert widget_item.widget.type == "Basic"


@pytest.mark.parametrize(
    "data",
    [
        {"name": "", "bio": "ok"},
        {"name": "A", "bio": "ok", "extra": "private"},
        {"name": "A", "bio": 5},
    ],
)
def test_exported_widget_input_schema_precedes_rendering(data):
    template = WidgetTemplate.from_file(_WIDGET_ASSETS / "basic_root.widget")
    with pytest.raises(ValueError, match="widget input") as error:
        template.build(data)
    assert "private" not in str(error.value)


def test_widget_accepts_pydantic_data_and_local_schema_references():
    from pydantic import BaseModel

    class Info(BaseModel):
        label: str

    widget = WidgetTemplate({
        "version": "1.0",
        "name": "Info",
        "template": '{"type":"Card","children":[{"type":"Text","value":{{ label | tojson }}}]}',
        "jsonSchema": {
            "type": "object",
            "$defs": {"title": {"type": "string", "minLength": 1}},
            "properties": {"label": {"$ref": "#/$defs/title"}},
        },
    })
    data = Info(label='A "quoted" value')
    assert (
        widget.build(data).model_dump(mode="json")["children"][0]["value"] == data.label
    )
    with pytest.raises(ValueError, match="widget input"):
        widget.build(Info(label=""))


def test_template_requires_a_known_schema_and_resolves_no_external_resources():
    definition = {
        "version": "1.0",
        "name": "Card",
        "template": '{"type":"Card","children":[]}',
    }
    for schema in [{"$schema": "urn:unknown"}, {"type": "unknown"}]:
        with pytest.raises(ValueError, match="schema"):
            WidgetTemplate({**definition, "jsonSchema": schema})
    template = WidgetTemplate({
        **definition,
        "jsonSchema": {"$ref": "urn:example:missing"},
    })
    with pytest.raises(ValueError, match="reference"):
        template.build()


def test_widget_requires_source_and_preserves_input():
    from jinja2 import Template
    from jinja2.exceptions import SecurityError

    with pytest.raises(TypeError, match="source"):
        WidgetTemplate({"name": "Card", "version": "1.0", "template": Template("text")})
    data = {"entries": ["initial"]}
    template = WidgetTemplate({
        "name": "Card",
        "version": "1.0",
        "template": """{% set ignored = entries.append('added') %}{"type":"Card","children":[]}""",
    })
    with pytest.raises(SecurityError):
        template.build(data)
    assert data == {"entries": ["initial"]}
