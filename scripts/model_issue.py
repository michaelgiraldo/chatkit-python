"""Reconcile one public picker issue using only completed monitor results."""

import json
import os
import re
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

REPO = "michaelgiraldo/chatkit-python"
HOME = f"https://github.com/{REPO}"
GUIDE = f"{HOME}/blob/main/docs/guides/let-users-pick-tools-and-models.md"
TITLE = "Review model availability for the example picker"
START = "<!-- turnspan:model-picker:start -->"
END = "<!-- turnspan:model-picker:end -->"
RUN = "\n\n[Monitor run]"


class TrackerWarning(Exception):
    """A safe, actionable message for the public workflow summary."""


def unique_results(pairs: list[tuple[str, str]]) -> dict[str, str]:
    results = dict(pairs)
    if len(results) != len(pairs):
        raise ValueError("Duplicate picker ID.")
    return results


def report() -> str:
    """Only allow configured IDs, known states and canonical shutdown dates."""
    models = os.environ["PICKER_MODELS"].split()
    results = json.loads(os.environ["CATALOG"], object_pairs_hook=unique_results)
    through = date.fromisoformat(os.environ["THROUGH"])
    if not models or not isinstance(results, dict) or sorted(results) != sorted(models):
        raise ValueError("Incomplete catalog check.")

    findings = []
    for name in sorted(models):
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", name):
            raise ValueError("Invalid picker ID.")
        value = results[name]
        if value == "ok":
            continue
        if value == "missing":
            findings.append(
                f"- `{name}` was absent from the monitored project’s catalog."
            )
        else:
            day = date.fromisoformat(value)
            if day.isoformat() != value or day > through:
                raise ValueError("Invalid shutdown date.")
            findings.append(f"- `{name}` has an announced shutdown date of **{day}**.")

    if os.environ["CHECK_STATUS"] != ("3" if findings else "0"):
        raise ValueError("Catalog report disagrees with the check.")
    if not findings:
        return "All example models are listed and passed the 30-day shutdown check."
    return (
        f"Review the [example model picker]({GUIDE}#configure-the-model-picker-in-the-composer).\n\n"
        + "\n".join(findings)
        + "\n\nCheck project access and announced shutdowns before replacing a model. "
        "Run the monitor again on `main` to verify the change."
    )


def github(
    path: str,
    *,
    pages: bool = False,
    method: str = "GET",
    fields: dict[str, str] | None = None,
) -> Any:
    command = ["gh", "api", f"repos/{REPO}/{path}", "--method", method]
    if pages:
        command.extend(["--paginate", "--slurp"])
    if fields:
        command.extend(["--input", "-"])
    response = subprocess.run(
        command,
        input=json.dumps(fields) if fields else None,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return json.loads(response.stdout)


def find_tracker() -> dict[str, Any] | None:
    # List directly, including closed issues. Search indexing can lag creation.
    pages = github(
        "issues?state=all&creator=github-actions%5Bbot%5D&per_page=100", pages=True
    )
    if (
        not isinstance(pages, list)
        or not pages
        or not all(isinstance(page, list) for page in pages)
    ):
        raise ValueError("Incomplete issue list.")
    found = None
    for page in pages:
        for issue in page:
            if (
                "pull_request" in issue
                or issue["user"]["login"] != "github-actions[bot]"
            ):
                continue
            body = issue["body"] or ""
            if START not in body and END not in body and issue["title"] != TITLE:
                continue
            if (
                found is not None
                or body.count(START) != 1
                or body.count(END) != 1
                or body.index(START) > body.index(END)
            ):
                raise TrackerWarning(
                    "Could not verify a unique picker issue. Check the bot’s issue markers and duplicates."
                )
            found = issue
    return found


def reconcile() -> str:
    sha = os.environ["GITHUB_SHA"]
    run = os.environ["GITHUB_RUN_ID"]
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("GITHUB_EVENT_NAME")
        not in {"push", "schedule", "workflow_dispatch"}
        or not os.environ.get("GH_TOKEN")
        or not re.fullmatch("[0-9a-f]{40}", sha)
        or not re.fullmatch("[1-9][0-9]*", run)
    ):
        raise ValueError("Untrusted workflow context.")

    text = report()
    active = os.environ["CHECK_STATUS"] == "3"
    block = f"{START}\n{text}{RUN}({HOME}/actions/runs/{run})\n{END}"
    issue = find_tracker()
    if issue is None:
        if not active:
            return "No picker issue needed."
        path, method = "issues", "POST"
        fields = {"title": TITLE, "body": block}
        action = "Opened"
    else:
        number = issue["number"]
        if (
            type(number) is not int
            or number < 1
            or issue["state"] not in {"open", "closed"}
        ):
            raise ValueError("Invalid issue.")
        before, _, rest = issue["body"].partition(START)
        managed, _, after = rest.partition(END)
        previous = managed.replace("\r\n", "\n").partition(RUN)[0].strip()
        state = "open" if active else "closed"
        path, method = f"issues/{number}", "PATCH"
        fields = {"body": before + block + after}
        if state != issue["state"]:
            fields.update(
                state=state, state_reason="reopened" if active else "completed"
            )
            action = "Reopened" if active else "Closed"
        elif not active or previous == text:
            return f"Picker issue [#{number}]({HOME}/{path}) is unchanged."
        else:
            action = "Updated"

    # A queued run or an old manual rerun must not overwrite newer findings.
    if github("git/ref/heads/main")["object"]["sha"] != sha:
        raise TrackerWarning(
            "Skipped the issue update because main has advanced. Start a new monitor run on main."
        )
    saved = github(path, method=method, fields=fields)
    number = saved["number"]
    if type(number) is not int or number < 1:
        raise ValueError("Invalid issue number.")
    return f"{action} picker issue [#{number}]({HOME}/issues/{number})."


def main() -> None:
    try:
        message = reconcile()
    except TrackerWarning as warning:
        message = str(warning)
        print(f"::warning::{message}")
    except (
        KeyError,
        ValueError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        # A timed-out POST may have succeeded. Rediscover the issue on the
        # next run rather than retrying the write or exposing an API response.
        message = (
            f"Could not verify the picker issue ({type(error).__name__}). "
            "Check the monitor results, existing issues and workflow permissions before rerunning."
        )
        print(f"::warning::{message}")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as output:
        print(message, file=output)


if __name__ == "__main__":
    main()
