"""Check the standalone marks and both crops of the Fold artwork."""

import shutil
import subprocess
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


def test_only_social_card_needs_a_descriptor():
    builder = import_module("scripts.build-brand")
    banner, card = (
        ET.fromstring(builder.fold_artwork(social=social)) for social in (False, True)
    )
    assert not banner.findall("{*}text")
    assert [line.text for line in card.findall("{*}text")] == [
        "Self-hosted Python server",
        "for ChatKit",
    ]
    wordmark = ET.parse(BRAND / "wordmark.svg")
    for composition in (banner, card):
        image = composition.find("{*}image")
        assert image is not None
        assert image.attrib[f"{{{builder.XLINK}}}href"].startswith(
            "data:image/jpeg;base64,"
        )
        assert [p.attrib for p in composition.findall("{*}g/*")] == [
            p.attrib for p in wordmark.getroot() if p.tag != f"{{{builder.SVG}}}title"
        ]


@pytest.mark.skipif(
    not (shutil.which("rsvg-convert") and shutil.which("magick")),
    reason="Artwork export requires librsvg and ImageMagick 7",
)
def test_export_formats_and_dimensions(tmp_path: Path):
    brand, build = tmp_path / "brand", tmp_path / "build"
    import_module("scripts.build-brand").export(brand, build)
    for path, expected in [
        (brand / "turnspan.jpg", "JPEG 1684x691"),
        (BRAND / "turnspan.jpg", "JPEG 1684x691"),
        (build / "turnspan-social.png", "PNG 1280x640"),
    ]:
        assert (
            subprocess.check_output(
                ["magick", "identify", "-format", "%m %wx%h", str(path)], text=True
            )
            == expected
        )
