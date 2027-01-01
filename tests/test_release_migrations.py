"""Historical writers and a pre-bump candidate can have the same filename."""

from hashlib import sha256
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace

import pytest

from scripts.release_core import manifest_record


@pytest.mark.parametrize("valid", [True, False])
def test_writer_is_verified_separately_from_the_candidate(tmp_path, monkeypatch, valid):
    release = import_module("scripts.check-release")
    published = b"published writer"
    writer = release.Migration("20.0.0", sha256(published).hexdigest(), {})
    candidate = tmp_path / release.wheel_name(writer.version)
    candidate.write_bytes(b"candidate")
    monkeypatch.setattr(
        release,
        "urlopen",
        lambda url, timeout: BytesIO(published if valid else b"changed"),
    )
    if valid:
        historical = release.migration_wheel(tmp_path, writer)
        assert historical.name == candidate.name
        assert historical.read_bytes() == published
    else:
        with pytest.raises(ValueError, match="SHA-256"):
            release.migration_wheel(tmp_path, writer)
    assert candidate.read_bytes() == b"candidate"


@pytest.mark.parametrize(
    "extras", [None, "agents,fastapi", "agents,fastapi,sqlite", "fastapi,sqlite"]
)
def test_install_record_requires_current_extras(extras):
    release = import_module("scripts.check-release")
    version = "1.6.6+turnspan.18"
    manifest = {
        "schema_version": 1,
        "version": version,
        "tag": f"v{version}",
        "commit": "a" * 40,
        "wheel": {"filename": release.wheel_name(version), "sha256": "f" * 64},
    }
    if extras:
        manifest["extras"] = extras
    if extras == "fastapi,sqlite":
        assert manifest_record(manifest)["extras"] == extras
    else:
        with pytest.raises(ValueError, match="extras|fastapi"):
            manifest_record(manifest)


@pytest.mark.parametrize(
    "change", [None, "version", "git", "url", "commit", "index", "unexpected"]
)
def test_writer_verifies_the_installed_agents_source(monkeypatch, change):
    from tests import migrate_sqlite

    url = "https://github.com/openai/openai-agents-python.git"
    commit = "b" * 40
    vcs = SimpleNamespace(vcs="git", commit_id=commit)
    origin = SimpleNamespace(url=url, vcs_info=vcs)
    agents = SimpleNamespace(version="0.30.0", origin=origin)
    client = SimpleNamespace(version="3.77.0", origin=None)
    sdks = {"openai": client, "openai-agents": agents}
    monkeypatch.setattr(migrate_sqlite, "distribution", sdks.__getitem__)
    expected = f"git+{url}@{commit}"
    if change == "version":
        agents.version = "0.31.0"
    elif change == "git":
        vcs.vcs = "other"
    elif change == "url":
        origin.url = "https://example.test/other.git"
    elif change == "commit":
        vcs.commit_id = "a" * 40
    elif change == "index":
        agents.origin = None
    elif change == "unexpected":
        expected = None
    if change is None:
        migrate_sqlite.check_writer_sdks("3.77.0", "0.30.0", expected)
    else:
        with pytest.raises(AssertionError):
            migrate_sqlite.check_writer_sdks("3.77.0", "0.30.0", expected)
