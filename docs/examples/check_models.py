"""Check the configured model IDs without opening a conversation."""

import argparse
import asyncio
from datetime import date

from openai import AsyncOpenAI, OpenAIError
from openai.types import Model


class CatalogError(RuntimeError):
    """The catalog cannot answer the requested check."""


def _calendar_date(value: str) -> date:
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return day


async def _lookup(client: AsyncOpenAI, wanted: set[str]) -> dict[str, Model]:
    found: dict[str, Model] = {}
    cursors: set[str] = set()
    page = await client.models.list(limit=100, order="desc")
    while True:
        if not isinstance(page.data, list):
            raise CatalogError("Missing model list. Retry the check.")
        for model in page.data:
            if (
                not isinstance(model, Model)
                or not isinstance(model.id, str)
                or not model.id
            ):
                raise CatalogError("Missing model ID. Retry the check.")
            if model.id in wanted:
                found[model.id] = model
                if len(found) == len(wanted):
                    return found
        if page.has_more is False or "has_more" not in page.model_fields_set:
            return found

        # Automatic iteration can stop on a missing cursor or follow a cycle.
        cursor = page.last_id
        if (
            page.has_more is not True
            or not page.data
            or not isinstance(cursor, str)
            or not cursor.strip()
            or cursor in cursors
        ):
            raise CatalogError(
                "Model listing stopped making progress. Retry the check."
            )
        cursors.add(cursor)
        page = await page.get_next_page()


def _shutdown_date(model: Model) -> date | None:
    # The SDK maps both an omitted field and an explicit null to None.
    if "shutdown_date" not in model.model_fields_set:
        raise CatalogError(
            f"No shutdown information for {model.id}. Check API deprecations."
        )
    if model.shutdown_date is None:
        return None
    try:
        return _calendar_date(model.shutdown_date)
    except TypeError, ValueError:
        raise CatalogError(
            f"Invalid shutdown date for {model.id}. Check API deprecations."
        ) from None


async def check_models(
    client: AsyncOpenAI,
    model_ids: list[str],
    *,
    require_active_through: date | None = None,
) -> bool:
    """Report only requested IDs after completing the requested checks."""
    found = await _lookup(client, set(model_ids))
    report = []
    passed = True
    for model_id in dict.fromkeys(model_ids):
        if model_id not in found:
            report.append(f"{model_id}  not listed")
            passed = False
            continue

        model = found[model_id]
        status = "listed"
        if model.shutdown_date:
            status += f", scheduled shutdown {model.shutdown_date}"
        if require_active_through is not None:
            shutdown = _shutdown_date(model)
            if shutdown is not None and shutdown <= require_active_through:
                status += f", fails active-through check for {require_active_through}"
                passed = False
        report.append(f"{model_id}  {status}")

    for line in report:
        print(line)
    return passed


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-active-through",
        metavar="YYYY-MM-DD",
        help="Fail if a requested model has an announced shutdown on or before this date.",
    )
    parser.add_argument("models", nargs="+", metavar="MODEL")
    args = parser.parse_args()
    through = None
    if args.require_active_through is not None:
        try:
            through = _calendar_date(args.require_active_through)
        except ValueError:
            parser.error(
                "--require-active-through expects a calendar date in YYYY-MM-DD format"
            )
    try:
        async with AsyncOpenAI() as client:
            passed = await check_models(
                client, args.models, require_active_through=through
            )
            return 0 if passed else 1
    except CatalogError as error:
        parser.exit(2, f"{error}\n")
    except (OpenAIError, RuntimeError) as error:
        parser.exit(
            2,
            f"Could not complete the model listing ({type(error).__name__}). Check credentials and retry.\n",
        )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
