"""Preparation has a dry check and writes changes only after successful validation."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts import prepare_release as plan
from scripts.release_core import MANIFEST_NAME


@pytest.mark.parametrize(
    ("stable", "version", "kind"),
    [
        ("1.6.6+turnspan.19", "20.0.0", "major"),
        ("20.0.0", "20.0.1", "patch"),
        ("20.0.1", "20.1.0", "minor"),
        ("20.9.0", "20.10.0", "minor"),
        ("20.0.2", "21.0.0", "major"),
    ],
)
def test_version_policy(stable, version, kind):
    assert plan.increment(stable, version) == kind


@pytest.mark.parametrize(
    "version",
    [
        "1.6.6+turnspan.20rc1",
        "20",
        "v21.0.0",
        "021.0.0",
        "20.01.0",
        "20.0.0",
        "20.0.1rc1",
        "21.0.0.dev1",
        "20.1.1",
        "21.0.1",
        "20.0.2+test",
    ],
)
def test_invalid_or_stale_version(version):
    with pytest.raises(ValueError):
        plan.increment("20.0.0", version)


def fixture(root: Path, monkeypatch):
    guide = "migrations/19-to-20.md"
    identity = 'name = "turnspan"\nversion = "20.0.0"\n'
    for name, content in {
        "docs/" + guide: "Upgrade the distribution.",
        "docs/_edition.md": guide,
        "zensical.toml": guide,
        "pyproject.toml": "[project]\n" + identity,
        ".python-version": "3.14",
        "uv.lock": "[[package]]\n" + identity,
        "README.md": "Example",
        "turnspan/__init__.py": "from .server import Server as Server",
        "release/previous.json": "{}",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content)
    (root / "docs/release.md").write_text(
        "# Notes\n\n## Unreleased\n\nCorrect a typo.\n"
    )

    def stable(destination):
        (destination / MANIFEST_NAME).write_bytes(b"new verified manifest")
        with ZipFile(destination / "old.whl", "w") as wheel:
            wheel.write(root / "turnspan/__init__.py", "turnspan/__init__.py")
        return {"version": "20.0.0", "wheel": "old.whl"}

    def lock(command, cwd, check):
        assert command[:3] == ["uv", "--no-config", "lock"]
        file = cwd / "uv.lock"
        file.write_text(
            file.read_text().replace(
                'name = "turnspan"\nversion = "20.0.0"',
                'name = "turnspan"\nversion = "20.0.1"',
            )
        )

    monkeypatch.setattr(plan, "published", stable)
    monkeypatch.setattr(plan.subprocess, "run", lock)


def files(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_preparation_can_be_repeated_and_check_never_changes_files(
    tmp_path, monkeypatch
):
    fixture(tmp_path, monkeypatch)
    plan.prepare(tmp_path, target="20.0.1")
    assert "## Turnspan 20.0.1" in (tmp_path / "docs/release.md").read_text()
    assert plan.package_versions(tmp_path)[0] == "20.0.1"
    before = files(tmp_path)
    plan.prepare(tmp_path)
    plan.prepare(tmp_path, check=True)
    assert files(tmp_path) == before
    (tmp_path / "release/previous.json").write_bytes(b"stale")
    with pytest.raises(ValueError, match="writer"):
        plan.prepare(tmp_path, check=True)


@pytest.mark.parametrize(
    "problem", ["empty", "navigation", "duplicate", "missing", "api"]
)
def test_incomplete_preparation_preserves_edits(tmp_path, monkeypatch, problem):
    fixture(tmp_path, monkeypatch)
    if problem == "navigation":
        (tmp_path / "zensical.toml").write_text("")
    elif problem == "api":
        (tmp_path / "turnspan/models.py").write_text("def new_function(): pass")
    elif problem == "missing":
        (tmp_path / "docs/migrations/19-to-20.md").unlink()
    else:
        (tmp_path / "docs/release.md").write_text(
            "## Unreleased\n" * (2 if problem == "duplicate" else 1)
        )
    before = files(tmp_path)
    with pytest.raises((ValueError, FileNotFoundError)):
        plan.prepare(tmp_path, target="20.0.1")
    assert files(tmp_path) == before
