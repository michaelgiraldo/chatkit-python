"""Keep standalone artwork renderable in GitHub's SVG viewer."""

from importlib import import_module
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

BRAND = Path(__file__).resolve().parents[1] / "docs/assets/brand"


@pytest.mark.parametrize(
    "path", sorted(BRAND.glob("*.svg")), ids=lambda path: path.name
)
def test_artwork_references_only_embedded_shapes(path: Path):
    root = ET.parse(path)
    fragments = {f"#{node.attrib['id']}" for node in root.iter() if "id" in node.attrib}
    for node in root.iter():
        for key, value in node.attrib.items():
            if key.rsplit("}", 1)[-1] == "href":
                assert value in fragments, (
                    f"{path.name} needs an external or missing {value}"
                )


def test_compositions_match_source_artwork():
    for name, expected in import_module("scripts.build-brand").render_assets().items():
        assert (BRAND / name).read_text(encoding="utf-8") == expected, (
            f"Regenerate {name} with python scripts/build-brand.py"
        )
