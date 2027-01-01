"""Build through the same two paths used to verify the release candidate."""

import shutil
import tarfile
import tomllib
from importlib import import_module
from zipfile import ZipFile

import pytest

release = import_module("scripts.check-release")


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "sample project"
    package = source / "turnspan"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("x = 1\n")
    (package / "py.typed").touch()
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
        shutil.copyfile(release.ROOT / name, source / name)
    project = tomllib.loads((source / "pyproject.toml").read_text())["project"]
    return source, tmp_path / "dist", project["version"]


def test_sdist_and_direct_wheels_match_with_only_package_inputs(project):
    source, output, version = project
    (source / "turnspan/.local").touch()
    (source / "turnspan/stale.pyc").touch()
    (source / "build/lib/turnspan").mkdir(parents=True)
    (source / "build/lib/turnspan/stale.py").touch()
    wheel = release.build_wheel(source, output, version)
    with ZipFile(wheel) as archive:
        assert archive.read("turnspan/__init__.py") == b"x = 1\n"
        assert archive.read("turnspan/py.typed") == b""
        for name in ("LICENSE", "NOTICE"):
            path = f"turnspan-{version}.dist-info/licenses/{name}"
            assert archive.read(path) == (source / name).read_bytes()
    with tarfile.open(output / f"turnspan-{version}.tar.gz") as sdist:
        files = {item.name.split("/", 1)[1] for item in sdist if item.isfile()}
        assert files == {
            "pyproject.toml",
            "pyproject.toml.orig",
            "README.md",
            "LICENSE",
            "NOTICE",
            "PKG-INFO",
            "turnspan/__init__.py",
            "turnspan/py.typed",
        }


def test_rejects_byte_drift_even_with_identical_package_code(project, monkeypatch):
    build = release._build_once

    def changed(source, output, version, *, rebuild=False):
        wheel = build(source, output, version, rebuild=rebuild)
        if rebuild:
            with ZipFile(wheel, "a") as archive:
                archive.comment = b"different build environment"
        return wheel

    monkeypatch.setattr(release, "_build_once", changed)
    with pytest.raises(ValueError, match="not reproducible.*SHA-256"):
        release.build_wheel(*project)


@pytest.mark.parametrize("filename", ["py.typed", "unexpected.txt"])
def test_rejects_missing_type_marker_or_unexpected_package_data(project, filename):
    source, _, _ = project
    path = source / "turnspan" / filename
    if path.exists():
        path.unlink()
    else:
        path.touch()
    with pytest.raises(ValueError, match="Wheel source mismatch"):
        release.build_wheel(*project)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("turnspan/__init__.py", "Wheel contents differ from source"),
        ("LICENSE", "incorrect wheel LICENSE"),
        ("NOTICE", "incorrect wheel NOTICE"),
    ],
)
def test_rejects_source_or_license_drift(project, name, reason):
    source, _, version = project
    wheel = release._build_once(*project)
    (source / name).write_text("changed\n")
    with pytest.raises(ValueError, match=reason):
        release._check_wheel_files(source, wheel, version)
