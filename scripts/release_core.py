"""Shared package, release and verified migration identities. Standard library only."""

import hashlib
import json
import posixpath
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

REPO = "michaelgiraldo/chatkit-python"
GITHUB_REPO = f"https://github.com/{REPO}"
CI_RUN_PATTERN = rf"{re.escape(GITHUB_REPO)}/actions/runs/[0-9]+"
COMMIT_PATTERN = r"[0-9a-f]{40}"
SHA256_PATTERN = r"[0-9a-f]{64}"
RELEASE_PYTHONS = ("3.14", "3.15")
MANIFEST_NAME = "turnspan-release.json"
NOTES_NAME = "turnspan-release-notes.md"
APP_EXTRAS = "fastapi,sqlite"
# Canonical Python spellings. Only final versions are eligible for promotion.
NUMBER = r"(?:0|[1-9][0-9]*)"
FINAL = rf"(?:[2-9][0-9]|[1-9][0-9]{{2,}})\.{NUMBER}\.{NUMBER}"
CANDIDATE = rf"{FINAL}(?:rc[1-9][0-9]*)?"
LEGACY = r"1\.6\.6\+turnspan\.1[5-9]"


def package_name(version: str) -> str:
    if re.fullmatch(CANDIDATE, version):
        return "turnspan"
    if re.fullmatch(LEGACY, version):
        return "openai-chatkit"
    raise ValueError(f"Unsupported Turnspan version {version!r}")


def major(version: str) -> int:
    if package_name(version) == "turnspan":
        return int(version.split(".", 1)[0])
    return int(version.rsplit(".", 1)[1])


def label(version: str) -> str:
    return version if package_name(version) == "turnspan" else str(major(version))


def wheel_name(version: str) -> str:
    name = package_name(version).replace("-", "_")
    return f"{name}-{version}-py3-none-any.whl"


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def release_asset(version: str, filename: str) -> str:
    tag = quote(f"v{version}", safe="")
    return f"{GITHUB_REPO}/releases/download/{tag}/{quote(filename, safe='')}"


def requirement(version: str, digest: str) -> str:
    url = release_asset(version, wheel_name(version))
    return f"{package_name(version)}[{APP_EXTRAS}] @ {url}#sha256={digest}"


def install_command(version: str, digest: str) -> str:
    return f"python -m pip install '{requirement(version, digest)}'"


def manifest_record(manifest: object) -> dict[str, str]:
    if not isinstance(manifest, dict):
        raise ValueError("Expected a release manifest.")
    version, commit, wheel = (manifest.get(k) for k in ("version", "commit", "wheel"))
    if not isinstance(version, str):
        raise ValueError("Missing version.")
    name = package_name(version)
    modern = name == "turnspan"
    if (
        manifest.get("schema_version") != (2 if modern else 1)
        or manifest.get("distribution", "openai-chatkit") != name
    ):
        raise ValueError("Wrong release manifest schema or distribution.")
    if modern and not re.fullmatch(
        SHA256_PATTERN, str(manifest.get("notes_sha256", ""))
    ):
        raise ValueError("Missing release notes digest.")
    if not isinstance(commit, str) or not re.fullmatch(COMMIT_PATTERN, commit):
        raise ValueError("The manifest needs a full lowercase commit SHA.")
    if manifest.get("tag") != f"v{version}" or not isinstance(wheel, dict):
        raise ValueError("The manifest needs the matching tag and wheel.")
    filename, digest = wheel.get("filename"), wheel.get("sha256")
    if (
        not isinstance(filename, str)
        or filename != wheel_name(version)
        or not isinstance(digest, str)
        or not re.fullmatch(SHA256_PATTERN, digest)
    ):
        raise ValueError("Invalid wheel filename or digest.")
    if manifest.get("extras") != APP_EXTRAS:
        raise ValueError(f"Install extras must be {APP_EXTRAS}.")
    return dict(
        version=version, commit=commit, wheel=filename, sha256=digest, extras=APP_EXTRAS
    )


@dataclass(frozen=True)
class SDKPins:
    openai: str
    agents: str
    agents_url: str | None

    @property
    def requirements(self) -> tuple[str, str]:
        agents = (
            f"openai-agents @ {self.agents_url}"
            if self.agents_url
            else f"openai-agents=={self.agents}"
        )
        return f"openai=={self.openai}", agents


def sdk_matrix(manifest: dict[str, Any]) -> dict[str, SDKPins]:
    """Preserve the installed version and exact source of each historical writer."""
    result: dict[str, SDKPins] = {}
    version = rf"{NUMBER}\.{NUMBER}\.{NUMBER}"
    rows = manifest.get("consumers")
    if not isinstance(rows, list):
        raise ValueError("Missing consumer matrix.")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed consumer row.")
        python = str(row.get("python"))
        series = python.rsplit(".", 1)[0]
        if series in result or not re.fullmatch(r"3\.1[45]\.[0-9]+", python):
            raise ValueError("Unexpected or duplicate consumer.")
        client, agents = row.get("openai"), row.get("openai-agents")
        if not isinstance(client, str) or not re.fullmatch(version, client):
            raise ValueError("Invalid openai pin in release matrix.")
        if not isinstance(agents, str) or not (
            match := re.fullmatch(rf"({version})(?: @ ({COMMIT_PATTERN}))?", agents)
        ):
            raise ValueError("Invalid openai-agents pin in release matrix.")
        # A manifest may supply a commit, never an arbitrary installation URL.
        sdk_version, commit = match.groups()
        url = (
            f"git+https://github.com/openai/openai-agents-python.git@{commit}"
            if commit
            else None
        )
        result[series] = SDKPins(client, sdk_version, url)
    if set(result) != set(RELEASE_PYTHONS):
        raise ValueError("Check both consumer Python versions.")
    if (
        any(pin.agents_url for pin in result.values())
        and len({(pin.agents, pin.agents_url) for pin in result.values()}) != 1
    ):
        raise ValueError("Both consumers must use the same Agents SDK Git revision.")
    return result


@dataclass(frozen=True)
class Migration:
    version: str
    digest: str
    dependencies: dict[str, SDKPins]


def previous(source: Path) -> Migration:
    data = json.loads((source / "release/previous.json").read_bytes())
    record = manifest_record(data)
    return Migration(record["version"], record["sha256"], sdk_matrix(data))


def release_section(source: Path, version: str, sha: str) -> str:
    changelog = (source / "docs/release.md").read_text(encoding="utf-8")
    number = label(version)
    title = (
        f"Turnspan {number}"
        if package_name(version) == "turnspan"
        else f"Turnspan {number} (`{version}`)"
    )
    heading = rf"^## {re.escape(title)}\n"
    matches = list(re.finditer(heading, changelog, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError(f"Expected one changelog section for {version}")
    content = re.split(
        r"^## ", changelog[matches[0].end() :], maxsplit=1, flags=re.MULTILINE
    )[0].strip()
    if not content:
        raise ValueError(f"The changelog section for {version} is empty")

    def pin_link(match: re.Match[str]) -> str:
        link = urlsplit(match[1])
        path = posixpath.normpath(posixpath.join("docs", link.path))
        target = f"{GITHUB_REPO}/blob/{sha}/{quote(path, safe='/')}"
        if link.fragment:
            target += f"#{quote(link.fragment)}"
        return f"]({target})"

    return re.sub(r"\]\((?![\w+.-]+:|[/#])([^\s)]+)\)", pin_link, content)


def package_versions(source: Path) -> tuple[str, dict[str, str]]:
    project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    version = project["version"]
    if project["name"] != "turnspan" or not re.fullmatch(CANDIDATE, version):
        raise ValueError("The source must declare a canonical Turnspan version.")
    lockfile = tomllib.loads((source / "uv.lock").read_text(encoding="utf-8"))
    locked = {package["name"]: package["version"] for package in lockfile["package"]}
    for package in lockfile["package"]:
        if package["name"] == "openai-agents" and (
            git := package.get("source", {}).get("git")
        ):
            revision = urlsplit(git).fragment
            if not re.fullmatch(COMMIT_PATTERN, revision):
                raise ValueError("Expected a full Agents SDK Git revision in uv.lock.")
            locked["openai-agents"] += f" @ {revision}"
    if locked.get("turnspan") != version:
        raise ValueError("Update uv.lock to match the source version.")
    return version, locked
