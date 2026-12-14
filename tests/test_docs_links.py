"""Exercise the manual's asset checks against a small Pages site."""

from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "zensical.toml").write_text(
        '[project]\nsite_url = "https://example.org/manual/"\n'
    )
    site = tmp_path / "site"
    (site / "guides" / "tools").mkdir(parents=True)
    (site / "index.html").write_text('<a href="guides/tools/">Tools</a>')
    checker = import_module("scripts.check-docs-links")
    monkeypatch.setattr(checker, "ROOT", tmp_path.resolve())

    def run(html: str) -> list[str]:
        (site / "guides" / "tools" / "index.html").write_text(html)
        return checker.check_links(site, stable=False)

    return run


def test_manual_assets_resolve_from_nested_page(check, tmp_path: Path):
    assets = tmp_path / "site" / "assets"
    assets.mkdir()
    (assets / "brand.svg").touch()
    (assets / "theme.css").touch()
    assert not check(
        """
        <img src="../../assets/brand.svg#mark">
        <link href="/manual/assets/theme.css?v=2" rel="stylesheet">
        <link rel="shortcut icon" href="https://example.org/manual/assets/brand.svg">
        <link rel="icon" href="data:image/svg+xml,%3Csvg/%3E">
        <img src="https://example.net/logo.svg">
        <link rel="canonical" href="/unrelated/">
        """
    )


@pytest.mark.parametrize(
    "element",
    [
        '<img src="brand.svg">',
        '<script type="module" src="missing.js"></script>',
        '<link href="theme.css" rel="stylesheet">',
        '<link rel="shortcut ICON" href="https://example.org/manual/missing.svg">',
    ],
)
def test_missing_assets_are_reported_on_the_referring_page(check, element):
    (error,) = check(element)
    assert error.startswith("guides/tools/index.html: ")
    assert "has no rendered file" in error


def test_asset_must_stay_in_pages_subpath(check):
    assert check('<img src="/assets/logo.svg">') == [
        "guides/tools/index.html: /assets/logo.svg leaves the project Pages path."
    ]


def test_readme_image_must_exist_but_code_example_is_ignored(check, tmp_path: Path):
    (tmp_path / "README.md").write_text(
        '<img src="logo.svg" alt="">\n\n`<img src="example.svg">`'
    )
    assert check("") == ["README.md: logo.svg has no checked-in file on GitHub."]
