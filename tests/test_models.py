import json

from pydantic import TypeAdapter

from turnspan.models import EntitySource, Source


def test_old_entity_preview_is_ignored_and_not_reemitted():
    source = TypeAdapter(Source).validate_json(
        '{"type":"entity","id":"example","title":"Example","preview":"lazy"}'
    )

    assert isinstance(source, EntitySource)
    assert source.id == "example"
    assert "preview" not in json.loads(source.model_dump_json())
