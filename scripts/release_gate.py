"""Authorize a specific protected-main commit from GitHub evidence."""

import argparse
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from scripts.release_core import COMMIT_PATTERN, FINAL, GITHUB_REPO, REPO


def api(path: str, *, pages: bool = False) -> Any:
    args = ["gh", "api", f"repos/{REPO}/{path}"]
    if pages:
        args.extend(["--paginate", "--slurp"])
    return json.loads(subprocess.check_output(args))


def passing_ci(sha: str, runs: list[dict[str, Any]]) -> str:
    eligible = [
        row
        for row in runs
        if row["head_sha"] == sha
        and row["head_branch"] == "main"
        and row["event"] in {"push", "workflow_dispatch"}
        and row["path"] == ".github/workflows/ci.yml"
        and (row.get("head_repository") or {}).get("full_name") == REPO
    ]
    latest = max(eligible, key=lambda row: (row["created_at"], row["id"]), default=None)
    if (
        not latest
        or latest["status"] != "completed"
        or latest["conclusion"] != "success"
    ):
        raise ValueError("The latest main CI for this exact commit must have passed.")
    return f"{GITHUB_REPO}/actions/runs/{latest['id']}"


def check_main(sha: str) -> str:
    if (
        not re.fullmatch(COMMIT_PATTERN, sha)
        or api("git/ref/heads/main")["object"]["sha"] != sha
    ):
        raise ValueError("Use the full commit ID at the current tip of main.")
    pages = api(
        f"actions/workflows/ci.yml/runs?branch=main&head_sha={sha}&per_page=100",
        pages=True,
    )
    return passing_ci(sha, [run for page in pages for run in page["workflow_runs"]])


def project_at(revision: str) -> dict[str, str]:
    data = subprocess.check_output(
        ["git", "show", f"{revision}:pyproject.toml"], text=True
    )
    return tomllib.loads(data)["project"]


def automatic(sha: str) -> bool:
    current = project_at(sha)
    return bool(
        current["name"] == "turnspan"
        and re.fullmatch(FINAL, current["version"])
        and current["version"] != project_at(f"{sha}^1")["version"]
    )


def select(sha: str, mode: str) -> dict[str, str]:
    if not re.fullmatch(COMMIT_PATTERN, sha):
        raise ValueError("Supply the full lowercase commit SHA.")
    if mode == "docs":
        # The read-only builder checks latest, the public tag and the manifest.
        return {"sha": sha, "mode": "docs"}
    if mode == "auto" and not automatic(sha):
        return {"sha": sha, "mode": "skip"}
    ci = check_main(sha)
    return {"sha": sha, "ci_url": ci, "mode": "release" if mode == "auto" else mode}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument(
        "--mode", required=True, choices=("auto", "verify", "release", "docs")
    )
    args = parser.parse_args()
    values = select(args.sha, args.mode)
    print(values)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        for name, value in values.items():
            print(f"{name}={value}", file=output)
