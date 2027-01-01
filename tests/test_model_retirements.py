"""Exercise the read-only deployment policy without a project credential."""

import re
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
    monkeypatch.setenv("HAS_CATALOG_KEY", "false")
    monkeypatch.delenv("REQUIRE_MODEL_CHECK", raising=False)


@pytest.mark.parametrize("required", ["", "false", "TRUE"])
def test_only_a_configured_key_sets_the_cutoff(required, monkeypatch, tmp_path):
    monkeypatch.setenv("REQUIRE_MODEL_CHECK", required)
    monkeypatch.setenv("HAS_CATALOG_KEY", "true")
    assert monitor.deadline(date(2028, 1, 30)) == date(2028, 2, 29)
    assert monitor.deadline(date(2028, 12, 30)) == date(2029, 1, 29)
    start = datetime.now(UTC).date()
    assert monitor.main() == 0
    end = datetime.now(UTC).date()
    assert (tmp_path / "output").read_text() in {
        f"through={day + timedelta(days=30)}\n" for day in (start, end)
    }


@pytest.mark.parametrize("required", ["", "false", "true"])
def test_missing_key_is_visible_and_never_runs_the_check(
    required, monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("REQUIRE_MODEL_CHECK", required)
    blocked = required == "true"
    assert monitor.main() == (2 if blocked else 0)
    assert not (tmp_path / "output").exists()
    assert ("blocked" if blocked else "skipped") in (tmp_path / "summary").read_text()
    assert ("::error::" if blocked else "::warning::") in capsys.readouterr().out


@pytest.mark.parametrize(
    "setting", ["EXPECTED_SHA", "REQUIRE_MODEL_CHECK", "HAS_CATALOG_KEY"]
)
def test_mismatched_revision_or_invalid_configuration_blocks_the_check(
    setting, monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("HAS_CATALOG_KEY", "true")
    monkeypatch.setenv(setting, "invalid\n::warning::untrusted")
    assert monitor.main() == 2
    assert not (tmp_path / "output").exists()
    assert "untrusted" not in (tmp_path / "summary").read_text()
    assert "untrusted" not in capsys.readouterr().out


def test_monitor_tracks_exactly_the_documented_model_picker():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/model-retirements.yml").read_text()
    guide = (root / "docs/guides/let-users-pick-tools-and-models.md").read_text()
    picker = re.findall(r'id: "(gpt-[\w.-]+)"', guide)
    command = workflow.split("docs/examples/check_models.py", 1)[1]
    assert picker and re.findall(r"gpt-[\w.-]+", command) == picker
    assert '--require-active-through "$THROUGH"' in command
