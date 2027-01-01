"""Decide whether the main deployment can run the read-only model check."""

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path


def deadline(today: date) -> date | None:
    if os.environ["EXPECTED_SHA"] != os.environ["GITHUB_SHA"]:
        raise ValueError("The authorized revision differs from the workflow commit.")
    required = os.environ.get("REQUIRE_MODEL_CHECK", "").lower()
    if required not in ("", "false", "true"):
        raise ValueError("Set TURNSPAN_REQUIRE_MODEL_CHECK to true or false.")
    has_key = os.environ["HAS_CATALOG_KEY"]
    if has_key not in ("false", "true"):
        raise ValueError("Cannot determine whether the catalog key is configured.")
    if has_key == "true":
        return today + timedelta(days=30)
    if required == "true":
        raise ValueError("Model checks require TURNSPAN_MODEL_CATALOG_KEY.")
    return None


def main() -> int:
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        try:
            through = deadline(datetime.now(UTC).date())
        except ValueError as error:
            print(f"::error::{error}")
            print(f"**Model check blocked.** {error}", file=summary)
            return 2
        if through is None:
            reason = "Model check skipped. TURNSPAN_MODEL_CATALOG_KEY is unset."
            print(f"::warning::{reason}")
            print(f"**{reason}** No catalog request was made.", file=summary)
            return 0
        print(
            f"### Checking model availability through {through} (UTC)\n", file=summary
        )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"through={through}", file=output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
