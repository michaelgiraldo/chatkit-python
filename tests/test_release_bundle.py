"""Exercise the read-only public verification boundary without network or credentials."""

import json
from email.message import Message
from hashlib import sha256 as hash_bytes
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from zipfile import ZipFile

import pytest

from scripts import release_bundle as verify
from scripts.release_core import (
    GITHUB_REPO,
    MANIFEST_NAME,
    NOTES_NAME,
    install_command,
    sha256,
    wheel_name,
)

SHA = "b" * 40


def make_bundle(
    directory: Path,
    version: str = "20.0.0",
    *,
    metadata: str | None = None,
    agents: str = "openai-agents>=0.30.0,<1",
) -> dict:
    directory.mkdir(exist_ok=True)
    wheel = directory / wheel_name(version)
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"turnspan-{version}.dist-info/METADATA",
            f"Name: turnspan\nVersion: {metadata or version}\nRequires-Dist: {agents}\n\n",
        )
    digest = sha256(wheel)
    ci = f"{GITHUB_REPO}/actions/runs/123"
    notes = directory / NOTES_NAME
    notes.write_text(f"{version} {SHA} {ci}\n{install_command(version, digest)}\n")
    manifest = dict(
        schema_version=2,
        version=version,
        tag=f"v{version}",
        distribution="turnspan",
        commit=SHA,
        ci_url=ci,
        notes_sha256=sha256(notes),
        wheel=dict(filename=wheel.name, sha256=digest),
        extras="fastapi,sqlite",
        browser=True,
        consumers=[
            {"python": f"3.{minor}.1", "openai": "3.76.1", "openai-agents": "0.30.0"}
            for minor in (14, 15)
        ],
    )
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest))
    return manifest


def github_release(directory: Path, *, draft: bool = False) -> dict:
    return dict(
        id=123,
        tag_name="v20.0.0",
        name="Turnspan 20.0.0",
        target_commitish=SHA,
        draft=draft,
        prerelease=False,
        immutable=not draft,
        body=(directory / NOTES_NAME).read_text().replace("\n", "\r\n"),
        assets=[
            dict(name=p.name, state="uploaded", digest="sha256:" + sha256(p))
            for p in directory.iterdir()
            if p.name != NOTES_NAME
        ],
    )


@pytest.mark.parametrize(
    "problem",
    [
        "wheel",
        "metadata",
        "sha",
        "extra",
        "notes",
        "ci_url",
        "browser",
        "consumers",
        "tag",
        "schema_version",
        "distribution",
    ],
)
def test_reject_unverified_bundle(tmp_path, problem):
    data = make_bundle(tmp_path, metadata="20.0.1" if problem == "metadata" else None)
    if problem in data:
        data[problem] = None
        (tmp_path / MANIFEST_NAME).write_text(json.dumps(data))
    elif problem == "extra":
        (tmp_path / "extra.whl").touch()
    elif problem == "notes":
        (tmp_path / NOTES_NAME).write_text("changed")
    with pytest.raises(ValueError):
        verify.check_bundle(
            tmp_path, "c" * 40 if problem == "sha" else SHA, hosted=True
        )


@pytest.mark.parametrize(
    "problem",
    [
        "",
        "immutable",
        "draft",
        "prerelease",
        "tag",
        "moved",
        "digest",
        "bytes",
        "notes",
        "assets",
    ],
)
@pytest.mark.parametrize("limited", [None, 403, 429, "workflow"])
def test_only_the_complete_stable_release_can_supply_the_manual(
    tmp_path, monkeypatch, problem, limited
):
    source = tmp_path / "bundle"
    make_bundle(source)
    release = github_release(source)
    if problem in ("draft", "prerelease", "immutable"):
        release[problem] = not release[problem]
    elif problem == "tag":
        release["tag_name"] = "v20.0.0rc1"
    elif problem == "digest":
        release["assets"][0]["digest"] = "sha256:" + "0" * 64
    elif problem == "assets":
        release["assets"] = []
    elif problem == "notes":
        release["body"] += "changed"
    elif problem == "bytes":
        (source / wheel_name("20.0.0")).write_bytes(b"substitution")

    if limited == "workflow":
        metadata_file = tmp_path / "latest.json"
        metadata_file.write_text(json.dumps(release))
        monkeypatch.setenv("TURNSPAN_RELEASE_METADATA", str(metadata_file))

    def fetch(url, timeout):
        if url.endswith("/latest"):
            assert limited != "workflow", (
                "Hosted checks already have the public metadata"
            )
            if limited:
                headers = Message()
                headers["X-RateLimit-Remaining"] = "0"
                raise HTTPError(url, limited, "Quota exhausted", headers, None)
            return BytesIO(json.dumps(release).encode())
        return BytesIO((source / Path(url).name).read_bytes())

    def metadata(path):
        assert limited in (403, 429) and path == "releases/latest"
        return release

    monkeypatch.setattr(verify, "urlopen", fetch)
    monkeypatch.setattr(verify, "api", metadata)
    monkeypatch.setattr(
        verify, "public_tag_target", lambda tag: "0" * 40 if problem == "moved" else SHA
    )
    destination = tmp_path / "download"
    destination.mkdir()
    if problem:
        with pytest.raises(ValueError):
            verify.published(destination, SHA)
    else:
        assert verify.published(destination, SHA)["version"] == "20.0.0"


def test_incomplete_hosted_metadata_stops_before_download(tmp_path, monkeypatch):
    metadata = tmp_path / "latest.json"
    metadata.write_text("{")
    monkeypatch.setenv("TURNSPAN_RELEASE_METADATA", str(metadata))
    monkeypatch.setattr(verify, "urlopen", lambda *a, **kw: pytest.fail("Network"))
    monkeypatch.setattr(verify, "api", lambda path: pytest.fail("Unexpected CLI read"))
    with pytest.raises(json.JSONDecodeError):
        verify.published(tmp_path, SHA)


@pytest.mark.parametrize(
    ("status", "remaining"), [(403, "7"), (403, None), (404, "0"), (503, "0")]
)
def test_other_http_failures_do_not_trigger_authenticated_reads(
    tmp_path, monkeypatch, status, remaining
):
    def denied(url, timeout):
        headers = Message()
        if remaining is not None:
            headers["X-RateLimit-Remaining"] = remaining
        raise HTTPError(url, status, "Unavailable", headers, None)

    monkeypatch.setattr(verify, "urlopen", denied)
    monkeypatch.setattr(
        verify, "api", lambda path: pytest.fail("Unexpected CLI lookup")
    )
    with pytest.raises(HTTPError) as caught:
        verify.published(tmp_path, SHA)
    with caught.value:
        assert caught.value.code == status


def test_exhausted_quota_without_cli_explains_the_recovery(tmp_path, monkeypatch):
    def limited(url, timeout):
        headers = Message()
        headers["X-RateLimit-Remaining"] = "0"
        raise HTTPError(url, 403, "Quota exhausted", headers, None)

    def missing(path):
        raise FileNotFoundError("gh")

    monkeypatch.setattr(verify, "urlopen", limited)
    monkeypatch.setattr(verify, "api", missing)
    with pytest.raises(ValueError, match="Sign in with gh or wait"):
        verify.published(tmp_path, SHA)


@pytest.mark.parametrize("propagates", [True, False])
def test_live_check_retries_stale_pages_but_never_accepts_them(monkeypatch, propagates):
    from scripts import verify_public

    calls = []

    def fetch(url, timeout):
        calls.append(url)
        return BytesIO(b"published" if len(calls) > 1 and propagates else b"stale")

    monkeypatch.setattr(verify_public, "urlopen", fetch)
    monkeypatch.setattr(verify_public.time, "sleep", lambda _: None)
    pages = {"": hash_bytes(b"published").hexdigest()}
    if propagates:
        verify_public.verify_live(pages, 1)
    else:
        with pytest.raises(ValueError, match="Live manual differs"):
            verify_public.verify_live(pages, 1)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "change", [None, "commit", "source", "index", "mixed", "unexpected-git"]
)
def test_both_consumers_match_the_git_requirement_in_the_wheel(tmp_path, change):
    revision = "a" * 40
    url = f"git+https://github.com/openai/openai-agents-python.git@{revision}"
    requirement = f"openai-agents @ {url}"
    if change == "source":
        requirement = requirement.replace("github.com", "example.test")
    if change == "index":
        requirement = "openai-agents==0.30.0"
    manifest = make_bundle(tmp_path, "23.0.0", agents=requirement)
    for row in manifest["consumers"]:
        if change != "unexpected-git":
            row["openai-agents"] = "0.30.0 @ " + (
                "c" * 40 if change == "commit" else revision
            )
    if change == "mixed":
        manifest["consumers"][1]["openai-agents"] = "0.30.0"
    (tmp_path / MANIFEST_NAME).write_text(json.dumps(manifest))
    if change is None:
        verify.check_bundle(tmp_path, SHA, hosted=True)
        pins = verify.sdk_matrix(manifest)["3.14"]
        assert pins.requirements == ("openai==3.76.1", requirement)
        assert pins.agents == "0.30.0" and pins.agents_url == url
    else:
        with pytest.raises(ValueError, match="Agents SDK"):
            verify.check_bundle(tmp_path, SHA, hosted=True)
