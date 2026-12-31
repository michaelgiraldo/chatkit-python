"""Check the configured model IDs without opening a conversation."""

import argparse
import asyncio

from openai import AsyncOpenAI, OpenAIError


async def check_models(client: AsyncOpenAI, model_ids: list[str]) -> bool:
    """Report only requested IDs. Stop as soon as all have been found."""
    wanted = set(model_ids)
    found: dict[str, str | None] = {}
    async for model in client.models.list(limit=100, order="desc"):
        if model.id in wanted:
            found[model.id] = model.shutdown_date
            if len(found) == len(wanted):
                break

    # Report missing IDs only after a successful listing.
    for model_id in dict.fromkeys(model_ids):
        if model_id not in found:
            print(f"{model_id}  not listed")
        elif shutdown := found[model_id]:
            print(f"{model_id}  listed, scheduled shutdown {shutdown}")
        else:
            print(f"{model_id}  listed")
    return wanted == found.keys()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", metavar="MODEL")
    args = parser.parse_args()
    try:
        async with AsyncOpenAI() as client:
            return 0 if await check_models(client, args.models) else 1
    except (OpenAIError, RuntimeError) as error:
        parser.exit(
            2,
            f"Could not complete the model listing ({type(error).__name__}). Check credentials and retry.\n",
        )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
