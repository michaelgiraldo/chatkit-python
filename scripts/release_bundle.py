"""Read-only verification shared by release preparation, promotion and Pages."""

import json
import os
import re
import subprocess
from email.parser import BytesParser
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from scripts.release_core import (
    CI_RUN_PATTERN,
    FINAL,
    GITHUB_REPO,
    MANIFEST_NAME,
    NOTES_NAME,
    REPO,
    install_command,
    manifest_record,
    package_name,
    release_asset,
    sdk_matrix,
    sha256,
)
from scripts.release_gate import api


def public_tag_target(tag: str) -> str | None:
    ref = f"refs/tags/{tag}"
    peeled_ref = f"{ref}^{{}}"
    result = subprocess.check_output(
        ["git", "ls-remote", "--tags", GITHUB_REPO, ref, peeled_ref],
        text=True,
    )
    refs = {}
    for line in result.splitlines():
        target, name = line.split("\t")
        refs[name] = target
    return refs.get(peeled_ref) or refs.get(ref)


def check_bundle(
    directory: Path, expected_sha: str = "", *, hosted: bool = False
) -> dict[str, str]:
    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    record = manifest_record(manifest)
    version, commit = record["version"], record["commit"]
    if expected_sha and commit != expected_sha:
        raise ValueError(f"The bundle is for {commit}. Expected {expected_sha}.")
    wheel, digest = directory / record["wheel"], record["sha256"]
    files = list(directory.iterdir())
    if {f.name for f in files} != {wheel.name, MANIFEST_NAME, NOTES_NAME} or any(
        f.is_symlink() or not f.is_file() for f in files
    ):
        raise ValueError("Expected exactly one wheel, manifest and release notes.")
    if sha256(wheel) != digest:
        raise ValueError("The wheel does not match the manifest SHA-256.")
    notes = (directory / NOTES_NAME).read_text(encoding="utf-8")
    if (
        manifest.get("schema_version") == 2
        and sha256(directory / NOTES_NAME) != manifest["notes_sha256"]
    ):
        raise ValueError("The release notes digest changed.")
    if any(
        value not in notes
        for value in (version, commit, digest, install_command(version, digest))
    ):
        raise ValueError("The notes and manifest describe different releases.")
    consumers = sdk_matrix(manifest)
    if hosted:
        ci_url = manifest.get("ci_url")
        if (
            not isinstance(ci_url, str)
            or not re.fullmatch(CI_RUN_PATTERN, ci_url)
            or ci_url not in notes
            or manifest.get("browser") is not True
        ):
            raise ValueError("Expected hosted verification with CI and Chromium.")
    with ZipFile(wheel) as archive:
        metadata = f"{wheel.name.removesuffix('-py3-none-any.whl')}.dist-info/METADATA"
        if archive.namelist().count(metadata) != 1:
            raise ValueError("Missing or duplicate wheel metadata.")
        headers = BytesParser().parsebytes(archive.read(metadata), headersonly=True)
        if headers["Name"] != package_name(version) or headers["Version"] != version:
            raise ValueError("The wheel metadata disagrees with the manifest.")
        pins = next(iter(consumers.values()))
        direct = [
            req
            for req in headers.get_all("Requires-Dist", [])
            if re.match(r"openai[-_.]agents\s*@", req, re.IGNORECASE)
        ]
        if direct != ([pins.requirements[1]] if pins.agents_url else []):
            raise ValueError(
                "The wheel and manifest disagree on the Agents SDK source."
            )
    print(f"Verified bundle for Turnspan {version} at {commit}.")
    return record


def asset_digests(release: dict[str, Any]) -> dict[str, str]:
    result = {}
    for asset in release["assets"]:
        name = asset["name"]
        if name in result or asset["state"] != "uploaded":
            raise ValueError(f"Duplicate or incomplete release asset {name}.")
        result[name] = asset["digest"]
    return result


def _latest_release() -> dict[str, Any]:
    # GitHub Actions reads metadata in a separate step with contents: read.
    # Asset downloads and tag verification always use the public endpoints.
    if metadata := os.environ.get("TURNSPAN_RELEASE_METADATA"):
        return json.loads(Path(metadata).read_text(encoding="utf-8"))
    try:
        with urlopen(
            f"https://api.github.com/repos/{REPO}/releases/latest", timeout=30
        ) as response:
            return json.load(response)
    except HTTPError as error:
        if (
            error.code not in (403, 429)
            or error.headers.get("X-RateLimit-Remaining") != "0"
        ):
            raise
        error.close()
        # Only the metadata lookup uses the CLI. Keep downloads public and
        # subject both paths to the same immutable release and digest checks.
        try:
            return api("releases/latest")
        except (OSError, subprocess.CalledProcessError) as unavailable:
            raise ValueError(
                "GitHub's public API quota is exhausted. Sign in with gh or wait for the quota to reset."
            ) from unavailable


def published(directory: Path, expected_sha: str = "") -> dict[str, str]:
    """Resolve latest once, then pin every download to its tag and check its bytes."""
    release = _latest_release()
    tag = release["tag_name"]
    version = tag.removeprefix("v")
    if (
        tag != f"v{version}"
        or release["draft"]
        or release["prerelease"]
        or (
            version != "1.6.6+turnspan.19"
            and (
                not re.fullmatch(FINAL, version) or release.get("immutable") is not True
            )
        )
    ):
        raise ValueError("Expected the latest stable, immutable Turnspan release.")
    target = public_tag_target(tag)
    if not target or (expected_sha and target != expected_sha):
        raise ValueError(
            f"Unexpected latest tag {tag} at {target}. Expected {expected_sha}."
        )
    assets = asset_digests(release)

    def download(name: str) -> None:
        with urlopen(release_asset(version, name), timeout=30) as response:
            data = response.read()
        path = directory / name
        path.write_bytes(data)
        if assets.get(name) != "sha256:" + sha256(path):
            raise ValueError(f"GitHub digest mismatch for {name}.")

    download(MANIFEST_NAME)
    # The last release before immutability was enabled. Never follow a moved legacy tag.
    if version == "1.6.6+turnspan.19" and sha256(directory / MANIFEST_NAME) != (
        "04f9057164d3384fb6965a65692aedc6bfb4d0778b20775ac36c17d535eca150"
    ):
        raise ValueError("The Turnspan 19 manifest changed.")
    record = manifest_record(json.loads((directory / MANIFEST_NAME).read_bytes()))
    if version != record["version"] or target != record["commit"]:
        raise ValueError("The published manifest disagrees with its tag.")
    download(record["wheel"])
    # GitHub may normalize Markdown line endings and trailing newlines.
    notes = release["body"].replace("\r\n", "\n").rstrip() + "\n"
    (directory / NOTES_NAME).write_bytes(notes.encode())
    return check_bundle(directory, target, hosted=True)
