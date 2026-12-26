"""Render exported ChatKit widget files with Jinja."""

import json
from pathlib import Path
from typing import Any

from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel
from referencing import Registry
from referencing.exceptions import Unresolvable

from . import widget_models

_jinja_env = ImmutableSandboxedEnvironment(undefined=StrictUndefined)


def _input_validator(schema: Any) -> Draft202012Validator:
    draft = Draft202012Validator.META_SCHEMA["$id"]
    if isinstance(schema, dict) and schema.get("$schema", draft) != draft:
        raise ValueError("Widget input schema must use JSON Schema Draft 2020-12.")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ValueError("Invalid widget input schema.") from None
    # Studio exports are self-contained. Never retrieve missing references.
    return Draft202012Validator(schema, registry=Registry())


class WidgetTemplate:
    """Load and render a `.widget` definition into a canonical widget tree."""

    def __init__(self, definition: dict[str, Any]):
        self.version = definition["version"]
        if self.version != "1.0":
            raise ValueError(f"Unsupported widget spec version: {self.version}")

        self.name = definition["name"]
        source = definition["template"]
        if not isinstance(source, str):
            raise TypeError("A widget template requires Jinja source text.")
        self._validator = (
            _input_validator(definition["jsonSchema"])
            if "jsonSchema" in definition
            else None
        )
        self._template = _jinja_env.from_string(source)

    @classmethod
    def from_file(cls, path: str | Path) -> WidgetTemplate:
        """Read a widget definition. Relative paths use the working directory."""
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def build(
        self, data: dict[str, Any] | BaseModel | None = None
    ) -> widget_models.WidgetRoot:
        """Render template data into a Card, ListView, or Basic widget tree."""
        context = (
            data.model_dump(mode="json") if isinstance(data, BaseModel) else data or {}
        )
        if self._validator is not None:
            try:
                if not self._validator.is_valid(context):
                    raise ValueError("Invalid widget input for this template.")
            except Unresolvable:
                raise ValueError("Unresolved widget schema reference.") from None
        return widget_models.WidgetRoot.model_validate_json(
            self._template.render(**context)
        )
