"""Exercise retry, approval and conflict handling entirely in memory."""

from pathlib import Path

import pytest

from scripts import promote_release as promote
from scripts.release_core import GITHUB_REPO, MANIFEST_NAME, REPO, sha256
from tests.test_release_bundle import SHA, github_release, make_bundle


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    bundle = tmp_path / "artifact"
    make_bundle(bundle)
    monkeypatch.chdir(tmp_path)
    pin = Path("release/previous.json")
    pin.parent.mkdir()
    pin.write_text('{"tag":"v19"}')
    latest = {
        "tag_name": "v19",
        "assets": [
            dict(name=MANIFEST_NAME, state="uploaded", digest="sha256:" + sha256(pin))
        ],
    }
    state = {"release": None, "tag": None, "writes": [], "latest": latest}
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(
        promote, "check_main", lambda sha: f"{GITHUB_REPO}/actions/runs/123"
    )
    monkeypatch.setattr(promote, "verify_environment", lambda: None)
    monkeypatch.setattr(promote, "public_tag_target", lambda tag: state["tag"])

    def api(path, *, pages=False):
        if path == "releases/latest":
            return latest
        if pages:
            return [[state["release"]]] if state["release"] else [[]]
        assert path == "releases/123"
        return state["release"]

    def change(method, path, **values):
        state["writes"].append(method)
        if method == "POST":
            assert (
                values["draft"]
                and values["target_commitish"] == SHA
                and path == "releases"
            )
            state["release"] = {
                **github_release(bundle, draft=True),
                **values,
                "assets": [],
            }
        else:
            assert method == "PATCH" and path == "releases/123"
            assert values == {"draft": False, "make_latest": "true"}
            state["release"].update(draft=False, immutable=True)
            state["tag"] = SHA
        return state["release"]

    def upload(args, check):
        assert args[:4] == ["gh", "release", "upload", "v20.0.0"] and args[-2:] == [
            "--repo",
            REPO,
        ]
        for filename in args[4:-2]:
            path = Path(filename)
            state["writes"].append(path.name)
            state["release"]["assets"].append(
                dict(name=path.name, state="uploaded", digest="sha256:" + sha256(path))
            )

    monkeypatch.setattr(promote, "api", api)
    monkeypatch.setattr(promote, "change", change)
    monkeypatch.setattr(promote.subprocess, "run", upload)
    digest = sha256(bundle / MANIFEST_NAME)

    def run(*, publish=False):
        promote.promote(bundle, SHA, digest, publish=publish)

    return run, state, bundle


def test_draft_publication_and_repeated_reruns(scenario):
    run, state, _ = scenario
    run()
    run()
    assert state["release"]["draft"]
    assert state["writes"] == [
        "POST",
        "turnspan-20.0.0-py3-none-any.whl",
        MANIFEST_NAME,
    ]
    run(publish=True)
    run(publish=True)
    run()
    assert state["writes"][3:] == ["PATCH"]


def test_only_draft_stage_can_resume_partial_upload(scenario):
    run, state, bundle = scenario
    draft = github_release(bundle, draft=True)
    missing = draft["assets"].pop()
    state["release"] = draft
    with pytest.raises(ValueError, match="incomplete"):
        run(publish=True)
    run()
    assert state["writes"] == [missing["name"]]


@pytest.mark.parametrize(
    "problem",
    [
        "environment",
        "missing",
        "head",
        "ci",
        "source",
        "target_commitish",
        "name",
        "body",
        "assets",
        "extra",
        "digest",
        "prerelease",
        "immutable",
        "moved",
        "tag",
        "latest",
        "artifact",
        "incomplete",
        "duplicate",
    ],
)
def test_disagreement_never_overwrites_or_publishes(scenario, problem, monkeypatch):
    run, state, bundle = scenario
    draft = github_release(bundle, draft=True)
    state["release"] = draft
    if problem == "environment":
        monkeypatch.setenv("GITHUB_REF", "refs/heads/branch")
    elif problem == "missing":
        state["release"] = None
    elif problem == "head":
        monkeypatch.setattr(
            promote,
            "check_main",
            lambda sha: (_ for _ in ()).throw(ValueError("main moved")),
        )
    elif problem == "ci":
        monkeypatch.setattr(promote, "check_main", lambda sha: "changed")
    elif problem == "source":
        Path("release/previous.json").write_text('{"tag":"stale"}')
    elif problem == "extra":
        draft["assets"].append(dict(name="other", state="uploaded", digest="0"))
    elif problem == "digest":
        draft["assets"][0]["digest"] = "sha256:" + "0" * 64
    elif problem == "immutable":
        draft.update(draft=False, immutable=False)
        state["tag"] = SHA
    elif problem == "tag":
        state["tag"] = SHA
    elif problem == "moved":
        state["tag"] = "c" * 40
    elif problem == "latest":
        state["latest"]["tag_name"] = "v21.0.0"
    elif problem == "artifact":
        (bundle / MANIFEST_NAME).write_text("{}")
    elif problem == "incomplete":
        draft["assets"][0]["state"] = "starter"
    elif problem == "duplicate":
        monkeypatch.setattr(promote, "api", lambda *a, **kw: [[draft], [draft]])
    elif problem == "assets":
        draft["assets"] = []
    else:
        draft[problem] = "different"
    with pytest.raises(ValueError):
        run(publish=True)
    assert state["writes"] == []


def test_preview_never_reaches_any_write(scenario):
    _, state, bundle = scenario
    for file in bundle.iterdir():
        file.unlink()
    make_bundle(bundle, "20.0.0rc1")
    with pytest.raises(ValueError, match="final"):
        promote.promote(bundle, SHA, sha256(bundle / MANIFEST_NAME), publish=False)
    assert state["writes"] == []


@pytest.mark.parametrize(
    "reviewers", [[], ["other"], ["other", REPO.split("/")[0]], [REPO.split("/")[0]]]
)
def test_environment_requires_only_the_owner(monkeypatch, reviewers):
    def environment(path):
        assert path == "environments/turnspan-publish"
        return {
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "reviewers": [{"reviewer": {"login": name}} for name in reviewers],
                }
            ]
        }

    monkeypatch.setattr(promote, "api", environment)
    if reviewers == [REPO.split("/")[0]]:
        promote.verify_environment()
    else:
        with pytest.raises(ValueError, match="approval"):
            promote.verify_environment()
