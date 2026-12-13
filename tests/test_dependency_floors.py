"""Check the upgrade policy against small manifests without installing packages."""

import runpy
from pathlib import Path

import pytest

CHECK_SDK = Path(__file__).resolve().parents[1] / "scripts" / "check-sdk.py"


@pytest.fixture
def check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "uv.lock").write_text(
        """
[[package]]
name = "shared-lib"
version = "2.1"

[[package]]
name = "docs-tool"
version = "3.0"
"""
    )
    return runpy.run_path(str(CHECK_SDK))["checked_minimums"]


def test_independent_extras_share_one_runtime_pin(check):
    Path("pyproject.toml").write_text(
        """
[project]
requires-python = ">=3.14"
dependencies = ["unused>=1; python_version < '3.14'"]
[project.optional-dependencies]
first = ["Shared_Lib>=2.1,<3"]
second = ["shared-lib~=2.1.0"]
[dependency-groups]
docs = ["docs-tool==3.0"]
dev = [{include-group = "docs"}]
"""
    )
    assert check() == ["shared-lib==2.1"]


def test_newer_extra_does_not_hide_stale_declarations(check):
    Path("pyproject.toml").write_text(
        """
[project]
dependencies = ["shared-lib>=2.0"]
[project.optional-dependencies]
first = ["shared-lib>=1"]
second = ["shared-lib>=2.1"]
[dependency-groups]
docs = ["docs-tool>=2.5"]
"""
    )
    with pytest.raises(SystemExit) as error:
        check()
    message = str(error.value)
    assert "project.dependencies: shared-lib>=2.0" in message
    assert "project.optional-dependencies.first: shared-lib>=1" in message
    assert "dependency-groups.docs: docs-tool>=2.5" in message
    assert "second" not in message


@pytest.mark.parametrize("specifier", ["<3", ">2", "==2.*", ">=2.1,!=2.1"])
def test_floor_must_be_explicit_and_allow_locked_version(check, specifier):
    Path("pyproject.toml").write_text(
        f'[project]\ndependencies = ["shared-lib{specifier}"]'
    )
    with pytest.raises(SystemExit, match="must declare 2.1 as its minimum"):
        check()


@pytest.mark.parametrize("versions", [[], ["2.0", "2.1"]])
def test_missing_or_ambiguous_lock_is_reported(check, versions):
    Path("pyproject.toml").write_text('[project]\ndependencies = ["shared-lib>=2.1"]')
    Path("uv.lock").write_text(
        'package = [{name = "transitive", version = "1.0"},'
        + "".join(f'{{name = "shared-lib", version = "{v}"}},' for v in versions)
        + "]"
    )
    with pytest.raises(SystemExit, match="expected one locked version for shared-lib"):
        check()
