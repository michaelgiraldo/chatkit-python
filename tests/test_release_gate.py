"""A PR, a stale success or a matching branch name in a fork cannot authorize release."""

import pytest

from scripts import release_gate as gate
from scripts.release_core import GITHUB_REPO, REPO

SHA = "a" * 40
RUN = dict(
    id=10,
    created_at="2026-01-01",
    head_sha=SHA,
    head_branch="main",
    head_repository={"full_name": REPO},
    status="completed",
    conclusion="success",
    path=".github/workflows/ci.yml",
    event="push",
)


@pytest.mark.parametrize(
    "override",
    [
        {"head_sha": "b" * 40},
        {"head_branch": "other"},
        {"head_repository": None},
        {"head_repository": {"full_name": "example/other"}},
        {"event": "pull_request"},
        {"event": "merge_group"},
        {"path": ".github/workflows/other.yml"},
        {"conclusion": "skipped"},
        {"status": "in_progress"},
    ],
)
def test_ineligible_runs(override):
    with pytest.raises(ValueError):
        gate.passing_ci(SHA, [{**RUN, **override}])


def test_latest_main_ci_outweighs_an_older_success():
    failed = {**RUN, "id": 11, "event": "workflow_dispatch", "conclusion": "failure"}
    with pytest.raises(ValueError):
        gate.passing_ci(SHA, [failed, RUN])
    assert (
        gate.passing_ci(SHA, [RUN, {**failed, "event": "pull_request"}])
        == f"{GITHUB_REPO}/actions/runs/10"
    )


@pytest.mark.parametrize(
    ("new", "mode"), [("20.0.0", "skip"), ("20.0.1rc1", "skip"), ("20.0.1", "release")]
)
def test_only_final_bumps_trigger_automatic_promotion(monkeypatch, new, mode):
    monkeypatch.setattr(
        gate,
        "project_at",
        lambda rev: dict(name="turnspan", version=new if rev == SHA else "20.0.0"),
    )
    monkeypatch.setattr(gate, "check_main", lambda sha: "checked")
    assert gate.select(SHA, "auto")["mode"] == mode


def test_manual_modes_cannot_escalate(monkeypatch):
    monkeypatch.setattr(gate, "api", lambda path: {"object": {"sha": "b" * 40}})
    with pytest.raises(ValueError, match="tip"):
        gate.select(SHA, "release")
    assert gate.select(SHA, "docs") == {"sha": SHA, "mode": "docs"}
    with pytest.raises(ValueError):
        gate.select("main", "docs")
    monkeypatch.setattr(gate, "check_main", lambda sha: "checked")
    assert gate.select(SHA, "verify")["mode"] == "verify"
