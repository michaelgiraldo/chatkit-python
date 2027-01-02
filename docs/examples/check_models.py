"""Check the configured model IDs without opening a conversation."""

import argparse
import asyncio
import json
import os
from datetime import date
from pathlib import Path

import httpx2
from openai import AsyncOpenAI, OpenAIError
from openai.types import Model


class CatalogError(RuntimeError):
    """The catalog cannot answer the requested check."""


def _setting(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or not value.isprintable() or value.strip() != value:
        raise CatalogError(f"Missing or invalid {name}.")
    return value


def _github_token() -> str:
    """Let the SDK request a fresh subject token for each exchange."""
    url = httpx2.URL(_setting("ACTIONS_ID_TOKEN_REQUEST_URL"))
    if (
        url.scheme != "https"
        or not url.host.endswith(".actions.githubusercontent.com")
        or url.port is not None
        or url.userinfo
        or url.fragment
    ):
        raise CatalogError("Unexpected GitHub OIDC endpoint.")
    audience = _setting("OPENAI_OIDC_AUDIENCE")
    bearer = _setting("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    response = httpx2.get(
        url.copy_set_param("audience", audience),
        headers={"Authorization": f"Bearer {bearer}"},
        follow_redirects=False,
        trust_env=False,
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("value") if isinstance(payload, dict) else None
    if (
        not isinstance(token, str)
        or not token
        or not token.isprintable()
        or " " in token
    ):
        raise CatalogError("GitHub returned an invalid OIDC token.")
    return token


def _github_client() -> AsyncOpenAI:
    # Only the dedicated Actions job uses federation. Never fall back to a key.
    if os.environ.get("GITHUB_ACTIONS") != "true" or any(
        os.environ.get(name)
        for name in (
            "OPENAI_API_KEY",
            "OPENAI_ADMIN_KEY",
            "OPENAI_BASE_URL",
            "OPENAI_CUSTOM_HEADERS",
            "OPENAI_PROJECT_ID",
            "OPENAI_ORG_ID",
        )
    ):
        raise CatalogError("Expected a clean GitHub Actions environment.")
    return AsyncOpenAI(
        workload_identity={
            "identity_provider_id": _setting("OPENAI_IDENTITY_PROVIDER_ID"),
            "service_account_id": _setting("OPENAI_SERVICE_ACCOUNT_ID"),
            "provider": {"token_type": "jwt", "get_token": _github_token},
        },
        timeout=15,
    )


def _calendar_date(value: str) -> date:
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return day


def _shutdown_record(model: Model) -> tuple[bool, str | None]:
    # The SDK maps both an omitted field and an explicit null to None.
    return "shutdown_date" in model.model_fields_set, model.shutdown_date


async def _lookup(
    client: AsyncOpenAI, wanted: set[str], *, require_complete: bool
) -> dict[str, Model]:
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
                previous = found.setdefault(model.id, model)
                if _shutdown_record(previous) != _shutdown_record(model):
                    raise CatalogError(
                        "Conflicting shutdown information. Retry the check."
                    )
        # A later page can contradict a shutdown date. Only a presence
        # check can stop as soon as every requested ID has been found.
        complete = len(found) == len(wanted)
        if complete and not require_complete:
            return found
        if "has_more" not in page.model_fields_set:
            # A single unpaged response can confirm presence. A paginated
            # listing must always terminate explicitly for a date check.
            if require_complete and (cursors or not complete):
                raise CatalogError("Cannot confirm the end of the model listing.")
            return found
        if page.has_more is False:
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
    present, value = _shutdown_record(model)
    if not present:
        raise CatalogError(
            f"No shutdown information for {model.id}. Check API deprecations."
        )
    if value is None:
        return None
    try:
        return _calendar_date(value)
    except TypeError, ValueError:
        raise CatalogError(
            f"Invalid shutdown date for {model.id}. Check API deprecations."
        ) from None


async def check_models(
    client: AsyncOpenAI,
    model_ids: list[str],
    *,
    require_active_through: date | None = None,
    actions_output: Path | None = None,
) -> bool:
    """Report only requested IDs after completing the requested checks."""
    found = await _lookup(
        client,
        set(model_ids),
        require_complete=require_active_through is not None
        or actions_output is not None,
    )
    report = []
    results = dict.fromkeys(model_ids, "ok")
    for model_id in results:
        if model_id not in found:
            report.append(f"{model_id}  not listed")
            results[model_id] = "missing"
            continue

        model = found[model_id]
        status = "listed"
        if model.shutdown_date:
            status += f", scheduled shutdown {model.shutdown_date}"
        if require_active_through is not None:
            shutdown = _shutdown_date(model)
            if shutdown is not None and shutdown <= require_active_through:
                status += f", fails active-through check for {require_active_through}"
                results[model_id] = shutdown.isoformat()
        report.append(f"{model_id}  {status}")

    for line in report:
        print(line)
    if actions_output is not None:
        # Only export complete results, never raw catalog entries or errors.
        with actions_output.open("a") as output:
            print(f"catalog={json.dumps(results)}", file=output)
    return all(value == "ok" for value in results.values())


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-active-through",
        metavar="YYYY-MM-DD",
        help="Fail if a requested model has an announced shutdown on or before this date.",
    )
    parser.add_argument(
        "--github-actions",
        action="store_true",
        help="Use GitHub Actions workload identity for the model monitor.",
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
    actions_output = None
    if args.github_actions and through and (path := os.getenv("GITHUB_OUTPUT")):
        actions_output = Path(path)
    try:
        async with _github_client() if args.github_actions else AsyncOpenAI() as client:
            passed = await check_models(
                client,
                args.models,
                require_active_through=through,
                actions_output=actions_output,
            )
            if passed:
                return 0
            # Distinguish completed findings from a process or pipeline failure.
            return 3 if args.github_actions else 1
    except CatalogError as error:
        parser.exit(2, f"{error}\n")
    except (
        OpenAIError,
        RuntimeError,
        httpx2.HTTPError,
        httpx2.InvalidURL,
        ValueError,
    ) as error:
        parser.exit(
            2,
            f"Could not complete the model listing ({type(error).__name__}). Check credentials and retry.\n",
        )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
