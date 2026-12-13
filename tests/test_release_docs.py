"""Keep preview and public manuals tied to their own release source."""

import shutil
import tomllib
from importlib import import_module
from pathlib import Path

import pytest


@pytest.mark.parametrize(("number", "preview"), [(16, False), (17, True), (17, False)])
def test_manual_uses_candidate_or_release_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, preview: bool
):
    builder = import_module("scripts.build-stable-docs")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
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


def test_shared_intro_works_without_checkout_assets():
    """The stable manual imports this section into an older release tree."""
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    _, intro = readme.split("<!-- --8<-- [start:intro] -->")
    intro, _ = intro.split("<!-- --8<-- [end:intro] -->")
    assert "Turnspan" in intro and "ChatKit" in intro
    assert "![" not in intro and "<img" not in intro
    assert "docs/" not in intro
