"""Run the issue lifecycle with a synthetic GitHub API, including failed writes."""

import json
import subprocess
import sys
from types import SimpleNamespace

import httpx2
import pytest

from docs.examples import check_models as catalog
from scripts import model_issue as tracker
from tests.helpers.provider import mock_client

SHA = "a" * 40
HEALTHY = {"alpha": "ok", "beta": "ok"}
MISSING = {"alpha": "missing", "beta": "ok"}
BOTH = {"alpha": "missing", "beta": "2028-02-29"}


@pytest.fixture
def github(monkeypatch, tmp_path):
    summary = tmp_path / "summary"
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REPOSITORY": tracker.REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": SHA,
        "GITHUB_RUN_ID": "123",
        "GITHUB_STEP_SUMMARY": str(summary),
        "GH_TOKEN": "synthetic-token",
        "PICKER_MODELS": "alpha beta",
        "THROUGH": "2028-02-29",
    }.items():
        monkeypatch.setenv(key, value)
    api = SimpleNamespace(pages=[[]], writes=[], requests=[], head=SHA, fail=None)

    def request(command, **options):
        assert command[:2] == ["gh", "api"]
        assert command[2].startswith(f"repos/{tracker.REPO}/")
        assert "synthetic-token" not in str(command)
        assert options["capture_output"] and options["check"] and options["timeout"]
        path = command[2].removeprefix(f"repos/{tracker.REPO}/")
        method = command[command.index("--method") + 1]
        api.requests.append((method, path))
        if api.fail == method:
            raise subprocess.CalledProcessError(1, command, stderr="synthetic-private")
        if method == "GET":
            if path == "git/ref/heads/main":
                result = {"object": {"sha": api.head}}
            else:
                assert path.startswith("issues?") and "state=all" in path
                assert "--slurp" in command and "--paginate" in command
                result = api.pages
        else:
            assert command[-2:] == ["--input", "-"]
            data = json.loads(options["input"])
            api.writes.append((method, path, data))
            if method == "POST":
                assert path == "issues"
                result = dict(
                    data, number=7, state="open", user={"login": "github-actions[bot]"}
                )
                api.pages[-1].append(result)
            else:
                assert (method, path) == ("PATCH", "issues/7")
                result = api.pages[-1][0]
                result.update(data)
            if api.fail == "timeout":
                raise subprocess.TimeoutExpired(
                    command, 30, stderr=b"synthetic-private"
                )
        return subprocess.CompletedProcess(command, 0, json.dumps(result))

    monkeypatch.setattr(tracker.subprocess, "run", request)

    def check(results, status=None):
        value = results if isinstance(results, str) else json.dumps(results)
        monkeypatch.setenv("CATALOG", value)
        if status is None:
            status = "0" if results == HEALTHY else "3"
        monkeypatch.setenv("CHECK_STATUS", status)
        summary.write_text("")
        tracker.main()
        return summary.read_text()

    api.check = check
    return api


def test_one_issue_across_repeated_findings_recovery_and_recurrence(
    github, monkeypatch
):
    assert "No picker issue" in github.check(HEALTHY)
    assert not github.writes
    assert "Opened" in github.check(MISSING)
    issue = github.pages[0][0]
    assert issue["title"] == tracker.TITLE
    assert "`alpha`" in issue["body"] and "beta" not in issue["body"]
    assert "catalog" in issue["body"] and "/actions/runs/123" in issue["body"]
    issue["body"] = "Human notes\n" + issue["body"] + "\nKeep this too."
    issue["title"] = "Edited by a maintainer"
    monkeypatch.setenv("GITHUB_RUN_ID", "456")
    monkeypatch.setenv("THROUGH", "2028-03-01")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert "unchanged" in github.check(MISSING)
    assert len(github.writes) == 1
    assert "Updated" in github.check(BOTH)
    assert "/actions/runs/456" in issue["body"]
    assert "`alpha`" in issue["body"] and "`beta`" in issue["body"]
    assert "2028-02-29" in issue["body"]
    assert "Updated" in github.check({"alpha": "ok", "beta": "2028-03-01"})
    assert "2028-03-01" in issue["body"] and "alpha" not in issue["body"]
    assert "Closed" in github.check(HEALTHY)
    assert issue["state"] == "closed" and issue["state_reason"] == "completed"
    assert "unchanged" in github.check(HEALTHY)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert "Reopened" in github.check(MISSING)
    assert issue["state"] == "open" and issue["state_reason"] == "reopened"
    assert issue["title"] == "Edited by a maintainer"
    assert issue["body"].startswith("Human notes\n") and issue["body"].endswith(
        "Keep this too."
    )
    assert [method for method, _, _ in github.writes] == ["POST"] + ["PATCH"] * 4


def test_search_all_pages_ignore_copied_markers_on_human_issues_and_prs(github):
    github.check(MISSING)
    issue = github.pages[0][0]
    others = [
        dict(issue, user={"login": "contributor"}, number=12),
        dict(issue, pull_request={}, number=13),
        dict(issue, title="Unrelated", body=None, number=14),
    ]
    github.pages = [others, [issue]]
    assert "Updated" in github.check(BOTH)
    assert all("beta" not in (row["body"] or "") for row in others)
    assert len(github.writes) == 2


@pytest.mark.parametrize("bad", ["duplicate", "no markers", "missing end", "inverted"])
def test_ambiguous_or_damaged_tracker_is_never_overwritten(github, bad):
    github.check(MISSING)
    issue = github.pages[0][0]
    if bad == "duplicate":
        github.pages.append([dict(issue, number=8)])
    elif bad == "no markers":
        issue["body"] = ""
    elif bad == "missing end":
        issue["body"] = tracker.START
    else:
        issue["body"] = tracker.END + tracker.START
    assert "Could not verify" in github.check(HEALTHY)
    assert "Could not verify" in github.check(BOTH)
    assert len(github.writes) == 1


@pytest.mark.parametrize(
    ("results", "status"),
    [
        ("", "0"),
        ("not json", "3"),
        (None, "0"),
        ([], "3"),
        ({"alpha": "ok"}, "0"),
        (dict(MISSING, private="missing"), "3"),
        (dict(MISSING, beta="2028-03-01"), "3"),
        (dict(MISSING, beta="20280229"), "3"),
        (dict(MISSING, beta=False), "3"),
        (dict(MISSING, beta="untrusted\\n::warning::private"), "3"),
        (HEALTHY, "1"),
        (HEALTHY, "2"),
        (HEALTHY, "3"),
        (MISSING, "0"),
        (MISSING, "127"),
    ],
)
def test_failed_or_invalid_results_cannot_modify_a_tracker(
    github, results, status, capsys
):
    github.check(MISSING)
    github.requests.clear()
    summary = github.check(results, status)
    assert not github.requests
    output = capsys.readouterr()
    assert "::warning::" in output.out and "Could not verify" in summary
    assert "private" not in output.out + output.err + summary


@pytest.mark.parametrize(
    ("name", "invalid"),
    [
        ("GITHUB_ACTIONS", "false"),
        ("GITHUB_REPOSITORY", "example/fork"),
        ("GITHUB_REF", "refs/heads/example"),
        ("GITHUB_EVENT_NAME", "pull_request"),
        ("GITHUB_SHA", "invalid"),
        ("GITHUB_RUN_ID", "123) @everyone"),
        ("GH_TOKEN", ""),
        ("PICKER_MODELS", "alpha beta beta"),
        ("THROUGH", "invalid"),
    ],
)
def test_untrusted_runs_never_contact_github(github, monkeypatch, name, invalid):
    monkeypatch.setenv(name, invalid)
    assert "Could not verify" in github.check(MISSING)
    assert not github.requests


@pytest.mark.parametrize("pages", [[], {}, [None], [[{}]], [[{"user": None}]]])
def test_invalid_issue_list_cannot_cause_duplicate_creation(github, pages):
    github.pages = pages
    assert "Could not verify" in github.check(MISSING)
    assert not github.writes


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH"])
def test_github_errors_warn_without_leaking_or_retrying(github, capsys, method):
    if method == "PATCH":
        github.check(MISSING)
    github.requests.clear()
    github.fail = method
    summary = github.check(BOTH)
    output = capsys.readouterr()
    assert sum(verb == method for verb, _ in github.requests) == 1
    assert "Could not verify" in summary and "::warning::" in output.out
    assert "synthetic" not in summary + output.out + output.err


def test_uncertain_creation_rediscovered_on_next_run(github):
    github.fail = "timeout"
    assert "Could not verify" in github.check(BOTH)
    github.fail = None
    assert "unchanged" in github.check(BOTH)
    assert len(github.writes) == 1


def test_stale_commit_cannot_create_or_clear_an_issue(github, capsys):
    github.head = "b" * 40
    assert "main has advanced" in github.check(BOTH)
    assert not github.writes
    github.head = SHA
    github.check(BOTH)
    github.head = "b" * 40
    assert "main has advanced" in github.check(HEALTHY)
    assert len(github.writes) == 1
    assert capsys.readouterr().out.count("::warning::") == 2


def test_unchanged_report_with_windows_line_endings_keeps_the_original_link(
    github, monkeypatch
):
    github.check(BOTH)
    issue = github.pages[0][0]
    issue["body"] = issue["body"].replace("\n", "\r\n")
    monkeypatch.setenv("GITHUB_RUN_ID", "789")
    assert "unchanged" in github.check(BOTH)
    assert len(github.writes) == 1
    assert "/actions/runs/123" in issue["body"]


def test_repeated_model_key_cannot_turn_a_finding_into_a_recovery(github):
    github.check(BOTH)
    duplicate = '{"alpha":"missing","alpha":"ok","beta":"ok"}'
    assert "Could not verify" in github.check(duplicate, "0")
    assert len(github.writes) == 1


@pytest.mark.parametrize("healthy", [False, True])
async def test_catalog_command_drives_the_issue_job(
    github, monkeypatch, tmp_path, healthy
):
    def respond(request):
        assert request.url.path == "/v1/models"
        names = ["alpha", "beta"] if healthy else ["beta"]
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "has_more": False,
                "data": [
                    {
                        "id": name,
                        "object": "model",
                        "created": 1,
                        "owned_by": "synthetic-private",
                        "shutdown_date": None if healthy else "2028-02-29",
                    }
                    for name in names
                ],
            },
        )

    output = tmp_path / "catalog"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(catalog, "_github_client", lambda: mock_client(respond))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_models",
            "--github-actions",
            "--require-active-through",
            "2028-02-29",
            "alpha",
            "beta",
        ],
    )
    status = await catalog.main()
    name, _, value = output.read_text().strip().partition("=")
    assert name == "catalog"
    summary = github.check(value, str(status))
    if healthy:
        assert "No picker issue" in summary and not github.writes
    else:
        assert "Opened" in summary
        body = github.writes[0][2]["body"]
        assert "`alpha`" in body and "`beta`" in body and "2028-02-29" in body
        assert "synthetic" not in body
