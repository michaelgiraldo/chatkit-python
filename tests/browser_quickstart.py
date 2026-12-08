"""Drive the official ChatKit component against the example's local HTTP server."""

import asyncio
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright, expect  # pyright: ignore[reportMissingImports]

from docs.examples.loopback_server import serve_loopback
from docs.examples.quickstart import create_app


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
            composer = chat.get_by_role("textbox", name="Message the AI")

            async def send(text: str) -> None:
                await composer.fill(text)
                await composer.press("Enter")

            await send("hello")
            reply = chat.get_by_text("Hello, world!", exact=True)
            await expect(reply).to_be_visible()

            await send("widget")
            await chat.get_by_role("button", name="Save demo state").click()
            saved_widget = chat.get_by_text("Widget state saved.", exact=True)
            await expect(saved_widget).to_be_visible()

            await send("slow")
            partial_reply = chat.get_by_text(re.compile(r"^The demo is streaming\."))
            await expect(partial_reply).to_be_visible()
            stop = chat.get_by_role("button", name="Stop response")
            await stop.click()
            await expect(stop).to_be_hidden()

            await page.reload()
            await page.locator("openai-chatkit").evaluate(
                """(chatkit) => {
                    window.turnspanHistoryEvents = [];
                    for (const state of ["open", "close"]) {
                        chatkit.addEventListener(`chatkit.history.${state}`, () => {
                            window.turnspanHistoryEvents.push(state);
                        });
                    }
                }"""
            )
            await chat.get_by_role("button", name="Conversation history").click()
            await page.wait_for_function(
                "window.turnspanHistoryEvents.includes('open')"
            )
            await chat.get_by_role("button", name="New thread", exact=True).click()
            await page.wait_for_function(
                "window.turnspanHistoryEvents.includes('close')"
            )
            await expect(saved_widget).to_be_visible()
            await expect(partial_reply).to_be_visible()
            await expect(partial_reply).not_to_contain_text("Step 12.")

            await send("hello again")
            await expect(reply).to_have_count(2)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(check_browser())
    print(
        "ChatKit browser check passed for widget actions, stop, reload, and follow-up."
    )
