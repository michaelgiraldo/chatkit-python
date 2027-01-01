"""Exercise the advisory check without credentials or a network request."""

import re
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from scripts import model_retirements as monitor


@pytest.fixture(autouse=True)
def actions(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("EXPECTED_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("OPENAI_IDENTITY_PROVIDER_ID", "test-provider")
    monkeypatch.setenv("OPENAI_SERVICE_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OPENAI_OIDC_AUDIENCE", "https://catalog.example.test/v1")


def test_configured_identity_sets_the_cutoff(tmp_path, capsys):
    assert monitor.deadline(date(2028, 1, 30)) == date(2028, 2, 29)
    assert monitor.deadline(date(2028, 12, 30)) == date(2029, 1, 29)
    start = datetime.now(UTC).date()
    assert monitor.main() == 0
    end = datetime.now(UTC).date()
    assert (tmp_path / "output").read_text() in {
        f"through={day + timedelta(days=30)}\n" for day in (start, end)
    }
    assert "UTC" in (tmp_path / "summary").read_text()
    assert not capsys.readouterr().out


@pytest.mark.parametrize("setting", monitor.IDENTITY_SETTINGS)
@pytest.mark.parametrize("value", [None, "", " ", "invalid\n::warning::untrusted"])
def test_incomplete_identity_cannot_activate_monitoring(
    setting, value, monkeypatch, tmp_path, capsys
):
    if value is None:
        monkeypatch.delenv(setting)
    else:
        monkeypatch.setenv(setting, value)
    # Neither an ambient SDK key nor the retired settings authorize a fallback.
    monkeypatch.setenv("OPENAI_API_KEY", "untrusted")
    monkeypatch.setenv("HAS_CATALOG_KEY", "true")
    monkeypatch.setenv("REQUIRE_MODEL_CHECK", "true")
    assert monitor.main() == 0
    assert not (tmp_path / "output").exists()
    summary = (tmp_path / "summary").read_text()
    output = capsys.readouterr().out
    assert "skipped" in summary and "No catalog request" in summary
    assert output.startswith("::warning::")
    assert "untrusted" not in output + summary


@pytest.mark.parametrize(
    ("revision", "expected"),
    [
        ("a" * 40, "b" * 40),
        ("a" * 40, None),
        (None, None),
        ("abc", "abc"),
        ("invalid\n::warning::untrusted", "invalid\n::warning::untrusted"),
    ],
)
def test_invalid_revision_refuses_the_check_even_without_identity(
    revision, expected, monkeypatch, tmp_path, capsys
):
    monkeypatch.delenv("OPENAI_SERVICE_ACCOUNT_ID")
    for key, value in (("GITHUB_SHA", revision), ("EXPECTED_SHA", expected)):
        if value is None:
            monkeypatch.delenv(key)
        else:
            monkeypatch.setenv(key, value)
    assert monitor.main() == 2
    assert not (tmp_path / "output").exists()
    summary = (tmp_path / "summary").read_text()
    output = capsys.readouterr().out
    assert "refused" in summary and output.startswith("::error::")
    assert "untrusted" not in output + summary


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("0", "passed"),
        ("3", "unavailable or scheduled"),
        ("1", "inconclusive"),
        ("2", "inconclusive"),
        ("127", "inconclusive"),
        ("", "inconclusive"),
        ("0\n::warning::untrusted", "inconclusive"),
    ],
)
def test_cli_reports_catalog_results_without_blocking_or_echoing(
    status, result, tmp_path
):
    # The reporting step needs neither identity settings nor workflow outputs.
    summary = tmp_path / "summary"
    summary.write_text("Prior catalog summary\n")
    process = subprocess.run(
        [sys.executable, "-I", monitor.__file__, "--report", status],
        env={"GITHUB_STEP_SUMMARY": str(summary)},
        text=True,
        capture_output=True,
        check=True,
    )
    report = summary.read_text()
    assert report.startswith("Prior catalog summary\n") and result in report
    assert ("::warning::" in process.stdout) is (status != "0")
    assert "untrusted" not in report + process.stdout + process.stderr


def test_federated_job_is_main_only_and_independent_of_releases():
    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    workflow = (workflows / "model-retirements.yml").read_text()
    release = (workflows / "turnspan-release.yml").read_text()
    assert "model-retirements" not in release and "needs.models" not in release
    assert "pull_request" not in workflow and "workflow_call" not in workflow
    assert "github.repository == 'michaelgiraldo/chatkit-python'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "id-token: write" in workflow and "contents: read" in workflow
    assert "secrets." not in workflow and "--github-actions" in workflow
    assert "steps.checkout.outputs.commit" in workflow
    for setting in monitor.IDENTITY_SETTINGS:
        assert f"vars.TURNSPAN_{setting}" in workflow


def test_monitor_tracks_exactly_the_documented_model_picker():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/model-retirements.yml").read_text()
    guide = (root / "docs/guides/let-users-pick-tools-and-models.md").read_text()
    picker = re.findall(r'id: "(gpt-[\w.-]+)"', guide)
    models = workflow.split("PICKER_MODELS: ", 1)[1].splitlines()[0]
    assert picker and models.split() == picker
    assert 'read -r -a models <<< "$PICKER_MODELS"' in workflow
    assert '--require-active-through "$THROUGH"' in workflow
    assert '"${models[@]}"' in workflow


def test_issue_job_only_receives_completed_checks_without_openai_access():
    workflow = (
        Path(__file__).resolve().parents[1] / ".github/workflows/model-retirements.yml"
    ).read_text()
    check, issue = workflow.split("\n  issue:\n")
    assert "group: turnspan-model-monitor" in check
    assert "cancel-in-progress: false" in check
    assert "- scripts/model_issue.py" in check
    assert "issues: write" not in check and "GH_TOKEN" not in check
    assert "catalog: ${{ steps.catalog.outputs.catalog }}" in check
    assert 'echo "status=$status" >> "$GITHUB_OUTPUT"' in check
    assert "needs: check" in issue
    assert "github.ref == 'refs/heads/main'" in issue
    assert "needs.check.outputs.catalog != ''" in issue
    assert "needs.check.outputs.status == '0'" in issue
    assert "needs.check.outputs.status == '3'" in issue
    assert "issues: write" in issue and "contents: read" in issue
    assert "GH_TOKEN: ${{ github.token }}" in issue
    assert "persist-credentials: false" in issue
    assert "OPENAI" not in issue and "id-token" not in issue
    assert "python3 -I scripts/model_issue.py" in issue
