"""Version boundaries for the distribution rename."""

from importlib import import_module

import pytest
from packaging.version import Version

from scripts.release_core import (
    label,
    major,
    package_name,
    package_versions,
    sdk_matrix,
    wheel_name,
)


@pytest.mark.parametrize("version", ["20.0.0", "20.0.0rc1", "20.10.3", "101.2.3"])
def test_independent_release_identity(version):
    assert str(Version(version)) == label(version) == version
    assert major(version) == Version(version).major
    assert package_name(version) == "turnspan"
    assert wheel_name(version) == f"turnspan-{version}-py3-none-any.whl"


@pytest.mark.parametrize(
    "version",
    [
        "1.6.6+turnspan.20",
        "20.0.0+rc1",
        "020.0.0",
        "20.00.0",
        "20",
        "20.0.0rc0",
        "20.0.0/../tag",
    ],
)
def test_only_canonical_release_names(version):
    with pytest.raises(ValueError):
        package_name(version)


def test_previous_release_stays_separate():
    assert (
        wheel_name("1.6.6+turnspan.19")
        == "openai_chatkit-1.6.6+turnspan.19-py3-none-any.whl"
    )
    assert major("1.6.6+turnspan.19") == 19


def test_release_notes_use_full_version(tmp_path):
    release = import_module("scripts.check-release")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/release.md").write_text(
        "## Turnspan 20.1.0\n\nFeature.\n\n## Turnspan 20.0.0\n\nFirst.\n"
    )
    assert release.release_section(tmp_path, "20.1.0", "a" * 40) == "Feature."


def test_each_consumer_keeps_its_own_pins():
    a = {"python": "3.14.1", "openai": "3.76.1", "openai-agents": "0.30.0"}
    b = a | {"python": "3.15.2", "openai": "3.76.2"}
    assert sdk_matrix({"consumers": [a, b]})["3.15"].requirements[0] == "openai==3.76.2"
    for rows in ([a], [a, a], [a, b | {"openai": "latest"}]):
        with pytest.raises(ValueError):
            sdk_matrix({"consumers": rows})


@pytest.mark.parametrize(
    "revision",
    [
        "main",
        "a" * 7,
        "A" * 40,
        "a" * 41,
        "g" * 40,
        "a" * 40 + "#fragment",
        "a" * 40 + "\n",
    ],
)
def test_rejects_noncanonical_agents_revisions(revision):
    rows = [
        {
            "python": f"3.{minor}.1",
            "openai": "3.77.0",
            "openai-agents": f"0.30.0 @ {revision}",
        }
        for minor in (14, 15)
    ]
    with pytest.raises(ValueError, match="openai-agents"):
        sdk_matrix({"consumers": rows})


def test_rejects_git_source_for_the_openai_client():
    rows = [
        {
            "python": f"3.{minor}.1",
            "openai": "3.77.0 @ " + "a" * 40,
            "openai-agents": "0.30.0",
        }
        for minor in (14, 15)
    ]
    with pytest.raises(ValueError, match="openai"):
        sdk_matrix({"consumers": rows})


@pytest.mark.parametrize("revision", ["a" * 40, "main"])
def test_record_the_locked_source_in_release_notes(tmp_path, revision):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="turnspan"\nversion="23.0.0"\n'
    )
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname="turnspan"\nversion="23.0.0"\n'
        '[[package]]\nname="openai-agents"\nversion="0.30.0"\n'
        f'source = {{ git = "https://github.com/openai/openai-agents-python.git#{revision}" }}\n'
    )
    if revision == "main":
        with pytest.raises(ValueError, match="Git revision"):
            package_versions(tmp_path)
    else:
        assert package_versions(tmp_path)[1]["openai-agents"] == f"0.30.0 @ {revision}"
