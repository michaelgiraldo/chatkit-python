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
