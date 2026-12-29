"""Drive the official ChatKit component against the example's local HTTP server."""

import asyncio
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright, expect  # pyright: ignore[reportMissingImports]

from docs.examples.loopback_server import serve_loopback
from docs.examples.quickstart import create_app
from tests.helpers.browser import expect_chatkit_event, send_message, start_message


async def check_browser() -> None:
    with TemporaryDirectory(prefix="chatkit-browser-") as directory:
        await _check_browser(Path(directory) / "chatkit-demo.db")


async def _check_browser(database: Path) -> None:
    async with (
        serve_loopback(create_app(database=database)) as url,
        async_playwright() as playwright,
    ):
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            await page.goto(url)
            chat = page.frame_locator('iframe[name="chatkit"]')

            await send_message(page, "hello")
            reply = chat.get_by_text("Hello, world!", exact=True)
            await expect(reply).to_be_visible()

            await send_message(page, "widget")
            await send_message(page, "widget")
            save_buttons = chat.get_by_role("button", name="Save demo state")
            await expect(save_buttons).to_have_count(2)
            async with page.expect_response(
                lambda response: (
                    response.url == f"{url}/chatkit"
                    and response.request.method == "POST"
                    and (response.request.post_data_json or {}).get("type")
                    == "threads.custom_action"
                )
            ) as saved_response:
                await save_buttons.nth(1).click()
            saved = await saved_response.value
            assert saved.ok
            await saved.finished()
            # Check the order too. Saving the first card would give the same counts.
            cards = save_buttons.or_(
                chat.get_by_text("Widget state saved.", exact=True)
            )
            expected_cards = ["Save demo state", "Widget state saved."]
            await expect(cards).to_have_text(expected_cards)

            await start_message(page, "slow")
            partial_reply = chat.get_by_text(re.compile(r"^The demo is streaming\."))
            await expect(partial_reply).to_be_visible()
            stop = chat.get_by_role("button", name="Stop response")
            await stop.click()
            await expect(stop).to_be_hidden()

            await page.reload()
            async with expect_chatkit_event(page, "history.open"):
                await chat.get_by_role("button", name="Conversation history").click()
            async with expect_chatkit_event(page, "history.close"):
                await chat.get_by_role("button", name="New thread", exact=True).click()
            await expect(cards).to_have_text(expected_cards)
            await expect(partial_reply).to_be_visible()
            await expect(partial_reply).not_to_contain_text("Step 12.")

            await send_message(page, "hello again")
            await expect(reply).to_have_count(2)
            await send_message(page, "remember")
            await expect(chat.get_by_text("Saved.", exact=True)).to_be_visible()
            await send_message(page, "recall")
            await expect(
                chat.get_by_text("The code is PINE-42.", exact=True)
            ).to_be_visible()
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(check_browser())
    print(
        "ChatKit browser check passed for widget actions, stop, reload, and follow-up."
    )
