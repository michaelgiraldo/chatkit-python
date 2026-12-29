"""Synchronize browser checks with the ChatKit web component."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from playwright.async_api import Page  # pyright: ignore[reportMissingImports]


@asynccontextmanager
async def expect_chatkit_event(page: Page, name: str) -> AsyncIterator[None]:
    """Listen before the action so even an immediate event belongs to this step."""
    state = await page.locator("openai-chatkit").evaluate_handle(
        """(chatkit, name) => {
            const state = {seen: false};
            chatkit.addEventListener(`chatkit.${name}`, () => { state.seen = true; }, {once: true});
            return state;
        }""",
        name,
    )
    try:
        yield
        await page.wait_for_function("state => state.seen", arg=state)
    finally:
        await state.dispose()


async def start_message(page: Page, text: str) -> None:
    """Submit without waiting so the caller can observe the in-flight request."""
    chat = page.frame_locator('iframe[name="chatkit"]')
    composer = chat.get_by_role("textbox", name="Message the AI")
    await composer.fill(text)
    await composer.press("Enter")


async def send_message(page: Page, text: str) -> None:
    """Visible reply text can arrive while the composer still ignores Enter."""
    async with expect_chatkit_event(page, "response.end"):
        await start_message(page, text)
