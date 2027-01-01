"""Prepare and report the advisory model catalog check in GitHub Actions."""

import argparse
import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

IDENTITY_SETTINGS = (
    "OPENAI_IDENTITY_PROVIDER_ID",
    "OPENAI_SERVICE_ACCOUNT_ID",
    "OPENAI_OIDC_AUDIENCE",
)


def deadline(today: date) -> date | None:
    revision = os.environ.get("GITHUB_SHA", "")
    expected = os.environ.get("EXPECTED_SHA")
    if revision != expected or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Cannot verify the authorized workflow commit.")
    for setting in IDENTITY_SETTINGS:
        value = os.environ.get(setting, "")
        if not value or not value.isprintable() or value != value.strip():
            return None
    return today + timedelta(days=30)


def summary(message: str) -> None:
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as output:
        print(message, file=output)


def warn(message: str) -> None:
    print(f"::warning::{message}")
    summary(f"**Advisory.** {message}")


def main(status: str | None = None) -> int:
    if status is not None:
        # Never relay issuer errors, credentials or a remote response to Actions.
        if status == "0":
            summary("All example models passed the availability check.")
        elif status == "3":
            warn(
                "An example model is unavailable or scheduled to shut down "
                "within 30 days. Review the model picker."
            )
        else:
            warn(
                "The model check was inconclusive. Verify workload identity "
                "and catalog access, then retry."
            )
        return 0

    try:
        through = deadline(datetime.now(UTC).date())
    except ValueError as error:
        print(f"::error::{error}")
        summary(f"**Model check refused.** {error}")
        return 2
    if through is None:
        warn(
            "Model check skipped. Check workload identity settings. "
            "No catalog request was made."
        )
        return 0

    summary(f"### Checking model availability through {through} (UTC)\n")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"through={through}", file=output)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", metavar="EXIT_CODE")
    raise SystemExit(main(parser.parse_args().report))
