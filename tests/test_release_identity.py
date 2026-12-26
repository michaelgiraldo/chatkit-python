"""Version boundaries for the distribution rename."""

from importlib import import_module

import pytest
from packaging.version import Version

from scripts.release_core import label, major, package_name, sdk_matrix, wheel_name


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
    assert sdk_matrix({"consumers": [a, b]})["3.15"][0] == "openai==3.76.2"
    for rows in ([a], [a, a], [a, b | {"openai": "latest"}]):
        with pytest.raises(ValueError):
            sdk_matrix({"consumers": rows})
