"""Historical writers and a pre-bump candidate can have the same filename."""

from hashlib import sha256
from importlib import import_module
from io import BytesIO

import pytest


@pytest.mark.parametrize("valid", [True, False])
def test_writer_is_verified_separately_from_the_candidate(tmp_path, monkeypatch, valid):
    release = import_module("scripts.check-release")
    published = b"published writer"
    writer = release.Migration(
        release.GUARDED_APPROVALS.version, sha256(published).hexdigest(), "synthetic"
    )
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
        assert release.manifest_record(manifest)["extras"] == extras
    else:
        with pytest.raises(ValueError, match="extras|fastapi"):
            release.manifest_record(manifest)


def test_archive_only_record_cannot_replace_the_verified_install(tmp_path, monkeypatch):
    release = import_module("scripts.check-release")
    sha = "a" * 40
    monkeypatch.setattr(release, "public_tag_target", lambda tag: sha)
    (tmp_path / "stable-release.toml").write_text(
        f'version = "1.6.6+turnspan.18"\ncommit = "{sha}"\n'
    )
    snippet = tmp_path / "install.md"
    with pytest.raises(ValueError, match="wheel filename"):
        release.sync_stable_install(tmp_path, sha, snippet_file=snippet)
    assert not snippet.exists()
