"""Exercise the manual's asset checks against a small Pages site."""

import json
from importlib import import_module
from pathlib import Path

import pytest

from scripts.release_core import GITHUB_REPO, install_command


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


@pytest.mark.parametrize("problem", ["", "wheel", "checkout", "migration", "heading"])
def test_stable_manual_requires_exact_install_and_checkout(
    tmp_path, monkeypatch, problem
):
    checker = import_module("scripts.check-docs-links")
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    (tmp_path / "zensical.toml").write_text(
        '[project]\nsite_url="https://example.org/manual/"'
    )
    (tmp_path / "stable-release.json").write_text(
        json.dumps(dict(version="20.0.0", sha256="2" * 64))
    )
    site = tmp_path / "site"
    (site / "quickstart").mkdir(parents=True)
    (site / "migrations/19-to-20").mkdir(parents=True)
    (site / "migrations/19-to-20/index.html").touch()
    command = install_command("20.0.0", "2" * 64)
    if problem == "wheel":
        command = command.replace("turnspan-20.0.0-", "turnspan-20.0.1-")
    checkout = "20.0.1" if problem == "checkout" else "20.0.0"
    (site / "quickstart/index.html").write_text(
        f"<code>git clone --branch v{checkout} --depth 1 {GITHUB_REPO}.git turnspan-demo</code>"
    )
    home = f"<code><span>python</span>{command[6:]}</code>"
    if problem != "migration":
        home += '<a href="migrations/19-to-20/">Upgrade</a>'
    if problem != "heading":
        home += '<h1 id="turnspan-2000-for-chatkit">Turnspan 20.0.0 for ChatKit</h1>'
    (site / "index.html").write_text(home)
    errors = checker.check_links(site, stable=True)
    assert bool(errors) == bool(problem)
    if problem:
        assert problem in errors[0]
