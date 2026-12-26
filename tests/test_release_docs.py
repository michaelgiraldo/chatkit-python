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


def _checkout(tmp_path: Path) -> Path:
    (tmp_path / "README.md").write_text("Current introduction")
    source = tmp_path / "checkout"
    root = Path(__file__).parents[1]
    docs = source / "docs"
    (docs / "migrations").mkdir(parents=True)
    (docs / "api/turnspan").mkdir(parents=True)
    (docs / "api/turnspan/index.md").touch()
    (docs / "migrations/17-to-18.md").touch()
    (docs / "migrations/18-to-19.md").touch()
    (docs / "_edition.md").write_text(
        'Local checkout\n--8<-- "README.md:intro"\n'
        "[Upgrade from Turnspan 18](migrations/18-to-19.md)\n"
        '--8<-- "docs/_checkout.md:command"\n'
    )
    (source / "README.md").write_text("Committed introduction")
    shutil.copyfile(root / "zensical.toml", source / "zensical.toml")
    for name in ("index.md", "quickstart.md"):
        shutil.copyfile(root / "docs" / name, docs / name)
    return source


@pytest.mark.parametrize("preview", [True, False])
def test_manual_uses_its_own_migration_and_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preview: bool
):
    builder = import_module("scripts.build-stable-docs")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    source = _checkout(tmp_path)
    docs = source / "docs"
    edition = docs / "_edition.md"
    before = edition.read_text()
    layout = (docs / "index.md").read_text()
    builder.prepare_pages(source, "1.6.6+turnspan.18", preview=preview)

    project = tomllib.loads((source / "zensical.toml").read_text())["project"]
    assert project["theme"]["logo"] == "assets/brand/symbol.svg"
    assert project["theme"]["favicon"] == "assets/brand/favicon.svg"
    assert "stylesheets/turnspan.css" in project["extra_css"]
    assert (docs / "index.md").read_text() == layout
    demo = (docs / "quickstart.md").read_text()
    if preview:
        # The first development commit can still carry the published version.
        assert project["site_name"] == "Turnspan preview"
        assert edition.read_text() == before
        assert "git clone --branch" not in demo
        assert (source / "README.md").read_text() == "Committed introduction"
    else:
        assert project["site_name"] == "Turnspan 18 for ChatKit"
        assert (source / "published-readme.md").read_text() == "Current introduction"
        data = edition.read_text()
        assert '--8<-- "published-readme.md:intro"' in data
        assert "[Upgrade from Turnspan 17](migrations/17-to-18.md)" in data
        assert "`openai-chatkit 1.6.6+turnspan.18`" in data
        assert "### Verified wheel" in data
        assert '--8<-- "stable-install.md:command"' in data
        assert "checkout.md" not in data
        clone = demo.index("git clone --branch v1.6.6+turnspan.18")
        assert demo.index("no model") < clone < demo.index("make demo")


@pytest.mark.parametrize(
    "missing", ["migrations/17-to-18.md", "_edition.md", "quickstart.md"]
)
def test_release_requires_its_migration_and_install_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
):
    builder = import_module("scripts.build-stable-docs")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    source = _checkout(tmp_path)
    path = source / "docs" / missing
    if missing == "quickstart.md":
        path.write_text("# Demo\n")
    else:
        path.unlink()
    with pytest.raises(ValueError, match="Missing"):
        builder.prepare_pages(source, "1.6.6+turnspan.18")


def test_shared_intro_works_without_checkout_assets():
    """The stable manual imports this section into an older release tree."""
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    _, intro = readme.split("<!-- --8<-- [start:intro] -->")
    intro, _ = intro.split("<!-- --8<-- [end:intro] -->")
    assert "Turnspan" in intro and "ChatKit" in intro
    assert "![" not in intro and "<img" not in intro
    assert "docs/" not in intro


@pytest.mark.parametrize("version", ["20.0.0", "20.1.2"])
def test_modern_manual_uses_the_full_version_but_the_major_upgrade(
    tmp_path, monkeypatch, version
):
    builder = import_module("scripts.build-stable-docs")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    source = _checkout(tmp_path)
    (source / "docs/migrations/19-to-20.md").touch()
    builder.prepare_pages(source, version)
    edition = (source / "docs/_edition.md").read_text()
    assert f"Turnspan {version} for ChatKit" in edition
    assert f"`turnspan {version}`" in edition
    assert "migrations/19-to-20.md" in edition
