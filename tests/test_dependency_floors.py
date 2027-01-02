"""Check the upgrade policy against small manifests without installing packages."""

import runpy
from pathlib import Path
from types import SimpleNamespace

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


def test_pinned_sdk_keeps_its_source_for_minimum_and_candidate_checks(check):
    revision = "a" * 40
    repo = "https://example.org/sdk.git"
    pin = f"openai-agents @ git+{repo}@{revision}"
    Path("pyproject.toml").write_text(f'[project]\ndependencies = ["{pin}"]')
    Path("uv.lock").write_text(f"""
[[package]]
name = "openai"
version = "3.72.0"

[[package]]
name = "openai-agents"
version = "0.27.0"
source = {{ git = "{repo}?rev={revision}#{revision}" }}
""")
    assert check() == [pin]
    candidates = runpy.run_path(str(CHECK_SDK))["sdk_pins"]
    assert candidates("3.73.0", "") == ["openai==3.73.0", pin]
    assert candidates("", "0.28.0") == ["openai==3.72.0", "openai-agents==0.28.0"]

    candidate = "b" * 40
    # A candidate must come from the official repository, even with another lock source.
    git = f"openai-agents @ git+https://github.com/openai/openai-agents-python.git@{candidate}"
    assert candidates("", "", candidate) == ["openai==3.72.0", git]
    assert candidates("3.73.0", "", candidate) == ["openai==3.73.0", git]
    with pytest.raises(SystemExit, match="either AGENTS_VERSION or AGENTS_REVISION"):
        candidates("", "0.28.0", candidate)


@pytest.mark.parametrize(
    "revision",
    [
        "main",
        "a" * 7,
        "A" * 40,
        "g" * 40,
        "a" * 41,
        "a" * 40 + "\n",
        "https://example.org/sdk.git@" + "a" * 40,
    ],
)
def test_candidate_requires_an_immutable_agents_commit(revision):
    candidates = runpy.run_path(str(CHECK_SDK))["sdk_pins"]
    with pytest.raises(SystemExit, match="AGENTS_REVISION must be"):
        candidates("3.73.0", "", revision)


@pytest.mark.parametrize(
    "mismatch", ["registry", "repo", "branch", "revision", "resolved"]
)
def test_same_version_cannot_hide_an_incorrect_git_lock(check, mismatch):
    revision = "a" * 40
    repo = "https://example.org/sdk.git"
    pin = f"shared-lib @ git+{repo}@{revision}"
    Path("pyproject.toml").write_text(f'[project]\ndependencies = ["{pin}"]')
    if mismatch == "repo":
        repo = "https://example.org/other.git"
    requested = {"branch": "main", "revision": "b" * 40}.get(mismatch, revision)
    resolved = "b" * 40 if mismatch == "resolved" else revision
    source = f'git = "{repo}?rev={requested}#{resolved}"'
    if mismatch == "registry":
        source = 'registry = "https://pypi.org/simple"'
    Path("uv.lock").write_text(f"""
[[package]]
name = "shared-lib"
version = "2.1"
source = {{ {source} }}
""")
    with pytest.raises(SystemExit, match="Git"):
        check()


@pytest.mark.parametrize(
    "installed", ["registry", "wrong_repo", "wrong_sha", "correct"]
)
def test_verify_actual_sdk_source(monkeypatch, installed):
    repo = "https://example.org/sdk.git"
    sha = "a" * 40
    origin = None
    if installed != "registry":
        origin = SimpleNamespace(
            url=repo if installed != "wrong_repo" else "https://example.org/other.git",
            vcs_info=SimpleNamespace(
                vcs="git", commit_id="b" * 40 if installed == "wrong_sha" else sha
            ),
        )
    monkeypatch.setattr(
        "importlib.metadata.distribution",
        lambda name: SimpleNamespace(version="0.27.0", origin=origin),
    )
    verify = runpy.run_path(str(CHECK_SDK))["verify_pin"]
    git = f"openai-agents @ git+{repo}@{sha}"
    index = "openai-agents==0.27.0"
    if installed == "correct":
        verify(git)
        with pytest.raises(SystemExit, match="Expected openai-agents=="):
            verify(index)
    else:
        with pytest.raises(SystemExit, match="Expected openai-agents @"):
            verify(git)
        if installed == "registry":
            verify(index)
