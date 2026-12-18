"""Keep preview and public manuals tied to their own release source."""

import shutil
import tomllib
from importlib import import_module
from pathlib import Path

import pytest


def test_release_notes_require_matching_turnspan_number(tmp_path: Path):
    release = import_module("scripts.check-release")
    docs = tmp_path / "docs"
    docs.mkdir()
    version = "1.6.6+turnspan.18"
    notes = docs / "release.md"
    notes.write_text(f"## Turnspan 17 (`{version}`)\n\nWrong release.\n")
    with pytest.raises(ValueError, match="Expected one changelog section"):
        release.release_section(tmp_path, version, "a" * 40)

    notes.write_text(f"## Turnspan 18 (`{version}`)\n\nCurrent release.\n")
    assert release.release_section(tmp_path, version, "a" * 40) == "Current release."


def _checkout(tmp_path: Path, number: int) -> Path:
    (tmp_path / "README.md").write_text("Current introduction")
    source = tmp_path / "checkout"
    docs = source / "docs"
    (docs / "api/turnspan").mkdir(parents=True)
    (docs / "api/turnspan/index.md").touch()
    (docs / "migrations").mkdir()
    migration = f"migrations/{number - 1}-to-{number}.md"
    (docs / migration).touch()
    (docs / "quickstart.md").write_text("# Quick start\n\nRun the demo.")
    (source / "README.md").write_text("Committed introduction")
    config = source / "zensical.toml"
    if number == 16:
        config.write_text(
            '[project]\nsite_name = "Turnspan for ChatKit"\n'
            "[project.theme]\nfont = false\n"
        )
    else:
        shutil.copyfile(Path(__file__).parents[1] / "zensical.toml", config)
    return source


@pytest.mark.parametrize(("number", "preview"), [(16, False), (17, True), (17, False)])
def test_manual_uses_candidate_or_release_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, preview: bool
):
    builder = import_module("scripts.build-stable-docs")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    source = _checkout(tmp_path, number)
    docs = source / "docs"
    config = source / "zensical.toml"
    migration = f"migrations/{number - 1}-to-{number}.md"
    version = f"1.6.6+turnspan.{number}"
    builder.prepare_pages(source, version, preview=preview)

    project = tomllib.loads(config.read_text())["project"]
    if number == 16:
        assert project["theme"] == {"font": False}
        assert "extra_css" not in project
    else:
        assert project["theme"]["logo"] == "assets/brand/symbol.svg"
        assert project["theme"]["favicon"] == "assets/brand/favicon.svg"
        assert "stylesheets/turnspan.css" in project["extra_css"]
    assert f"Turnspan {number}" in project["site_name"]
    assert ("preview" in project["site_name"]) == preview
    index = (docs / "index.md").read_text()
    assert migration in index
    quickstart = (docs / "quickstart.md").read_text()
    introduction = (source / "published-readme.md").read_text()
    if preview:
        assert project["site_name"] == f"Turnspan {number} preview"
        assert index.startswith(f"# Turnspan {number} for ChatKit (preview)\n")
        assert "stable-install.md" not in index
        assert "git clone" not in quickstart
        assert introduction == "Committed introduction"
    else:
        assert "stable-install.md" in index
        assert f"git clone --branch v{version}" in quickstart
        assert introduction == "Current introduction"


@pytest.mark.parametrize("preview", [True, False])
def test_themed_manual_keeps_layout_and_updates_edition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preview: bool
):
    builder = import_module("scripts.build-stable-docs")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    source = _checkout(tmp_path, 17)
    docs = source / "docs"
    root = Path(__file__).parents[1]
    layout = (root / "docs/index.md").read_text()
    (docs / "index.md").write_text(layout)
    edition = docs / "_edition.md"
    shutil.copyfile(root / "docs/_edition.md", edition)
    quickstart = docs / "quickstart.md"
    shutil.copyfile(root / "docs/quickstart.md", quickstart)

    builder.prepare_pages(source, "1.6.6+turnspan.17", preview=preview)

    assert (docs / "index.md").read_text() == layout
    demo = quickstart.read_text()
    if preview:
        assert "git clone --branch" not in demo
    else:
        clone = demo.index("git clone --branch v1.6.6+turnspan.17")
        assert demo.index("no model") < clone < demo.index("make demo")

    data = edition.read_text()
    assert '--8<-- "published-readme.md:intro"' in data
    assert "[Upgrade from Turnspan 16](migrations/16-to-17.md)" in data
    assert "`openai-chatkit 1.6.6+turnspan.17`" in data
    introduction = (source / "published-readme.md").read_text()
    if preview:
        assert introduction == "Committed introduction"
        assert "# Turnspan 17 for ChatKit (preview)" in data
        assert '--8<-- "docs/_checkout.md:command"' in data
        assert "Verified wheel" not in data and "stable-install.md" not in data
    else:
        assert introduction == "Current introduction"
        assert "### Verified wheel" in data
        assert '--8<-- "stable-install.md:command"' in data
        assert "(preview)" not in data and "checkout.md" not in data


def test_shared_intro_works_without_checkout_assets():
    """The stable manual imports this section into an older release tree."""
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    _, intro = readme.split("<!-- --8<-- [start:intro] -->")
    intro, _ = intro.split("<!-- --8<-- [end:intro] -->")
    assert "Turnspan" in intro and "ChatKit" in intro
    assert "![" not in intro and "<img" not in intro
    assert "docs/" not in intro
