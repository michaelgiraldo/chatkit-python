"""Exercise native continuations through the official ChatKit web component."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from urllib.parse import unquote, urlencode

from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunConfig,
    StopAtTools,
    function_tool,
    output_guardrail,
)
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext
from fastapi.responses import HTMLResponse
from playwright.async_api import Page, async_playwright, expect  # pyright: ignore[reportMissingImports]

from docs.examples.demo_app import DemoContext, create_example_app
from docs.examples.loopback_server import serve_loopback
from tests.helpers.browser import expect_chatkit_event, send_message, start_message
from tests.helpers.steering import PartialModel
from turnspan.agents import AgentContext
from turnspan.diagnostics import Diagnostic
from turnspan.server import Server
from turnspan.sqlite import SQLiteThreadStore
from turnspan.turns import TurnOutcome, TurnState

# Use the same public SDK options that a ChatKit integration supplies.
_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Native agent test</title>
<script src="https://cdn.platform.openai.com/deployments/chatkit/chatkit.js" async></script>
<style>openai-chatkit {display:block; height:95vh;}</style></head>
<body><openai-chatkit></openai-chatkit><script>
customElements.whenDefined("openai-chatkit").then(() => {
  const chat = document.querySelector("openai-chatkit");
  chat.setOptions({
    api: {url: new URL("/chatkit", location.href).href, domainKey: "local-dev"},
    initialThread: new URLSearchParams(location.search).get("thread"),
    threadItemActions: {retry: true},
    onClientTool: async ({name, params}) => {
      if (name !== "choose_color") throw new Error("Unexpected tool " + name);
      return {item_id: params.item_id, output: {color: "cobalt"}};
    },
  });
});
</script></body></html>"""


async def check_browser(database: Path, page: Page) -> None:
    owner = DemoContext()
    executions: list[str] = []
    reviews: list[str] = []
    waiting: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    superseded: asyncio.Queue[str] = asyncio.Queue()

    @function_tool
    async def choose_color(ctx: ToolContext[AgentContext[DemoContext]]) -> None:
        """Read the visitor's chosen color from the browser."""
        ctx.context.request_client_tool(ctx, name="choose_color", arguments={})

    @function_tool(needs_approval=True)
    async def publish_choice() -> str:
        """Publish the approved synthetic choice."""
        executions.append("published")
        return "approved-private-receipt"

    @output_guardrail
    async def review(_ctx, _agent, output):
        reviews.append(str(output))
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)

    async def finish(turn, outcome: TurnOutcome):
        if outcome is TurnOutcome.WAITING:
            waiting.put_nowait((turn.thread.id, turn.id))
        elif outcome is TurnOutcome.SUPERSEDED:
            superseded.put_nowait(turn.id)

    def reopen(model: ScriptedModel, delivery: Literal["streaming", "reviewed_text"]):
        store = SQLiteThreadStore[DemoContext](database)
        agent = Agent[AgentContext[DemoContext]](
            name="Color assistant",
            model=model,
            tools=[choose_color, publish_choice],
            tool_use_behavior=StopAtTools(stop_at_tool_names=["choose_color"]),
            output_guardrails=[review] if delivery == "reviewed_text" else [],
        )
        server = Server(
            agent,
            store=store,
            delivery=delivery,
            run_config=RunConfig(tracing_disabled=True),
            on_turn_finished=finish,
        )
        app = create_example_app(lambda _: server, lambda _: owner)

        @app.get("/")
        async def index() -> HTMLResponse:
            return HTMLResponse(_PAGE)

        return app, store, server

    chat = page.frame_locator('iframe[name="chatkit"]')

    original = ScriptedModel([
        [function_call("choose_color", {}, call_id="call_color")],
        [assistant_message("Selection saved.")],
        [assistant_message("Original summary.")],
        [assistant_message("Discard this answer.")],
    ])
    app, _, _ = reopen(original, "streaming")
    async with serve_loopback(app) as url:
        await page.goto(url)
        async with page.expect_response(
            lambda res: (
                res.url == f"{url}/chatkit"
                and res.request.method == "POST"
                and (res.request.post_data_json or {}).get("type")
                == "threads.add_client_tool_output"
            )
        ) as response:
            await send_message(page, "Select a color")
        saved = await response.value
        assert saved.ok
        await saved.finished()
        callback = saved.request.post_data_json
        assert callback is not None
        assert callback["params"]["result"]["output"] == {"color": "cobalt"}
        await expect(chat.get_by_text("Selection saved.", exact=True)).to_be_visible()
        await send_message(page, "Summarize it")
        await expect(chat.get_by_text("Original summary.", exact=True)).to_be_visible()
        await send_message(page, "Discard this question")
        await expect(
            chat.get_by_text("Discard this answer.", exact=True)
        ).to_be_visible()
        assert "cobalt" in json.dumps(original.calls[2].input)
        thread_id = callback["params"]["thread_id"]

    resumed = ScriptedModel([
        ModelStep(error=TimeoutError("synthetic retry failure")),
        [assistant_message("Revised summary.")],
        [function_call("publish_choice", {}, call_id="call_publish")],
    ])
    app, _, _ = reopen(resumed, "reviewed_text")
    async with serve_loopback(app) as url:
        thread_url = f"{url}/?{urlencode({'thread': thread_id})}"
        await page.goto(thread_url)
        await expect(
            chat.get_by_text("Discard this answer.", exact=True)
        ).to_be_visible()
        repeated = await page.request.post(f"{url}/chatkit", data=callback)
        assert repeated.ok and not (await repeated.body()).strip() and not resumed.calls

        async def regenerate() -> str:
            original_reply = chat.get_by_role("article").filter(
                has_text="Original summary."
            )
            await original_reply.hover()
            async with page.expect_response(
                lambda res: (
                    res.url == f"{url}/chatkit"
                    and res.request.method == "POST"
                    and (res.request.post_data_json or {}).get("type")
                    == "threads.retry_after_item"
                )
            ) as response:
                await original_reply.get_by_role(
                    "button", name="Regenerate message"
                ).click()
            retry = await response.value
            assert retry.ok
            await retry.finished()
            return retry.headers["x-request-id"]

        # A provisional failure may clear the browser's local reply. Reload
        # through the widget to prove the last published branch survived.
        reference = await regenerate()
        await expect(chat.get_by_text(f"Reference {reference}")).to_be_visible()
        await page.reload()
        await expect(chat.get_by_text("Original summary.", exact=True)).to_be_visible()
        await expect(
            chat.get_by_text("Discard this answer.", exact=True)
        ).to_be_visible()
        await regenerate()
        await expect(chat.get_by_text("Revised summary.", exact=True)).to_be_visible()
        assert len(resumed.calls) == 2
        native_input = json.dumps(resumed.calls[1].input)
        assert (
            "cobalt" in native_input
            and "Discard this question" not in native_input
            and "Original summary." not in native_input
        )
        await page.reload()
        await expect(chat.get_by_text("Revised summary.", exact=True)).to_be_visible()
        await expect(
            chat.get_by_text("Discard this answer.", exact=True)
        ).to_have_count(0)
        # The original browser tool may have emitted a waiting notification.
        while not waiting.empty():
            waiting.get_nowait()
        await send_message(page, "Publish after review")
        approved_thread, parent = await asyncio.wait_for(waiting.get(), timeout=15)
        assert approved_thread == thread_id
        assert not executions

    slow_started, release = asyncio.Event(), asyncio.Event()

    async def delayed(_call):
        slow_started.set()
        await release.wait()
        return [assistant_message("Stale delayed reply.")]

    final = ScriptedModel([
        [assistant_message("Approved and published.")],
        ModelStep.respond(delayed),
    ])
    app, store, server = reopen(final, "reviewed_text")
    async with serve_loopback(app) as url:
        # An app reviewer has its own authorized endpoint. Here we exercise its
        # server-side operation directly and observe its effect in the browser.
        (review_id,) = await store.load_pending_approval(thread_id, parent, owner)
        decisions = {review_id: True}
        accepted = await server.approve(thread_id, parent, decisions, owner)
        stream = await server.continue_approval(thread_id, accepted.turn_id, owner)
        events = [event async for event in stream]
        assert stream.final_state is TurnState.COMPLETED
        assert all(event.type != "thread.item.updated" for event in events)
        assert reviews.count("Approved and published.") == 1
        assert executions == ["published"] and len(final.calls) == 1
        assert "approved-private-receipt" in json.dumps(final.calls[0].input)
        replay = await server.approve(thread_id, parent, decisions, owner)
        assert (
            replay.turn_id == accepted.turn_id and replay.state is TurnState.COMPLETED
        )
        await page.goto(f"{url}/?{urlencode({'thread': thread_id})}")
        await expect(
            chat.get_by_text("Approved and published.", exact=True)
        ).to_be_visible()
        await expect(
            chat.get_by_text("approved-private-receipt", exact=True)
        ).to_have_count(0)

        # Two browser tabs and two independent servers share only the database.
        # Release the slower provider response only after the winning one commits.
        peer_model = ScriptedModel([
            [assistant_message("Newer reply.")],
            [function_call("publish_choice", {}, call_id="pending_at_delete")],
        ])
        peer_app, _, _ = reopen(peer_model, "reviewed_text")
        async with serve_loopback(peer_app) as peer_url:
            peer = await page.context.new_page()
            try:
                other = peer.frame_locator('iframe[name="chatkit"]')
                await peer.goto(f"{peer_url}/?{urlencode({'thread': thread_id})}")
                await expect(
                    other.get_by_text("Approved and published.", exact=True)
                ).to_be_visible()
                await start_message(page, "Start the slow reply")
                await asyncio.wait_for(slow_started.wait(), timeout=15)
                with closing(sqlite3.connect(database)) as db:
                    (old_turn,) = db.execute(
                        """SELECT id FROM thread_turns WHERE thread_id = ?
                        AND is_current = 1 AND state = 'running'""",
                        (thread_id,),
                    ).fetchone()
                await send_message(peer, "Use the newer reply")
                await expect(
                    other.get_by_text("Newer reply.", exact=True)
                ).to_be_visible()
                release.set()
                async with asyncio.timeout(15):
                    while await superseded.get() != old_turn:
                        continue
                assert (
                    await store.load_turn_state(thread_id, old_turn, owner)
                    is TurnState.SUPERSEDED
                )
                await page.reload()
                await expect(
                    chat.get_by_text("Newer reply.", exact=True)
                ).to_be_visible()
                await expect(
                    chat.get_by_text("Stale delayed reply.", exact=True)
                ).to_have_count(0)

                # Delete with a pending review as well as a completed approval receipt.
                await send_message(peer, "Request another approval")
                pending_thread, _ = await asyncio.wait_for(waiting.get(), timeout=15)
                assert pending_thread == thread_id and executions == ["published"]
                native = json.dumps(peer_model.calls[-1].input)
                assert "Newer reply." in native and "Stale delayed reply." not in native
                await _delete_thread(peer, peer_url, database, thread_id)
            finally:
                release.set()
                await peer.close()


async def _delete_thread(
    page: Page, base_url: str, database: Path, thread_id: str
) -> None:
    # This isolated database contains one conversation. Verify each kind of
    # private row was present, so an empty table cannot mask missing coverage.
    tables = (
        "threads",
        "items",
        "thread_turns",
        "client_tool_callbacks",
        "approval_checkpoints",
        "approval_receipts",
        "model_exchanges",
        "model_message_parents",
    )

    def counts():
        with closing(sqlite3.connect(database)) as conn:
            return {
                table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in tables
            }

    before = counts()
    assert all(before.values()), before
    chat = page.frame_locator('iframe[name="chatkit"]')
    await chat.get_by_role("button", name="Conversation history").click()
    row = chat.get_by_role("button", name="New thread", exact=True)
    await row.hover()
    await row.get_by_role("button").click()
    await chat.get_by_role("menuitem", name="Delete").click()
    dialog = chat.get_by_role("dialog", name="Delete chat?")
    async with page.expect_response(
        lambda r: (
            r.url == f"{base_url}/chatkit"
            and r.request.method == "POST"
            and (r.request.post_data_json or {}).get("type") == "threads.delete"
        )
    ) as response:
        await dialog.get_by_role("button", name="Delete", exact=True).click()
    deleted = await response.value
    deletion = deleted.request.post_data_json
    assert deleted.ok and deletion is not None
    assert deletion["params"]["thread_id"] == thread_id
    await deleted.finished()
    assert counts() == dict.fromkeys(tables, 0)
    await page.goto(base_url)
    await chat.get_by_role("button", name="Conversation history").click()
    await expect(chat.get_by_text("Chat history", exact=True)).to_be_visible()
    await expect(row).to_have_count(0)


async def check_browser_error(database: Path, page: Page) -> None:
    """A visitor can give support the same reference the observer received."""
    reports: list[Diagnostic] = []

    async def unavailable(_):
        raise TimeoutError("synthetic private provider input")

    model = ScriptedModel([ModelStep(responder=unavailable)])
    server = Server[DemoContext](
        Agent(name="Test", model=model),
        store=SQLiteThreadStore[DemoContext](database),
        on_diagnostic=reports.append,
        run_config=RunConfig(tracing_disabled=True),
    )
    app = create_example_app(lambda _: server, lambda _: DemoContext())

    @app.get("/")
    async def index() -> HTMLResponse:
        return HTMLResponse(_PAGE)

    async with serve_loopback(app) as url:
        await page.goto(url)
        frame = page.frame_locator('iframe[name="chatkit"]')
        async with page.expect_response(
            lambda response: (
                response.url == f"{url}/chatkit"
                and response.request.method == "POST"
                and (response.request.post_data_json or {}).get("type")
                == "threads.create"
            )
        ) as pending:
            await start_message(page, "Show the recovery instruction")
        response = await pending.value
        await response.finished()
        (report,) = reports
        reference = response.headers["x-request-id"]
        assert reference == report.request_id and report.stage == "agent_model"
        await expect(frame.get_by_text(f"Reference {reference}")).to_be_visible(
            timeout=10000
        )
        await expect(
            frame.get_by_text("synthetic private provider input")
        ).to_have_count(0)
        assert len(model.calls) == 1


async def check_live_input(database: Path, page: Page) -> None:
    """Interrupt a visible draft via a separate authenticated turn handle."""
    owner = DemoContext()
    model = PartialModel("steer", "response.output_item.done", reuse=True)

    def worker() -> Server[DemoContext]:
        return Server(
            Agent(name="Guide", model=model),
            store=SQLiteThreadStore[DemoContext](database),
            run_config=RunConfig(tracing_disabled=True),
            live_input=True,
        )

    server = worker()
    app = create_example_app(lambda _: server, lambda _: owner)

    @app.get("/")
    async def index() -> HTMLResponse:
        return HTMLResponse(_PAGE)

    async with serve_loopback(app) as url:
        await page.goto(url)
        chat = page.frame_locator('iframe[name="chatkit"]')
        draft = chat.get_by_text("First", exact=True)
        revised = chat.get_by_text("Revised", exact=True)
        async with expect_chatkit_event(page, "response.end"):
            async with page.expect_response(
                lambda res: (
                    res.url == f"{url}/chatkit" and "x-turnspan-turn-id" in res.headers
                )
            ) as response:
                await start_message(page, "Start a reply")
            headers = (await response.value).headers
            thread = unquote(headers["x-turnspan-thread-id"])
            turn = unquote(headers["x-turnspan-turn-id"])
            await asyncio.wait_for(model.blocked.wait(), 10)
            await expect(draft).to_be_visible()
            await worker().steer(
                thread, turn, "Change course", owner, message_id="edit"
            )
        await expect(revised).to_be_visible()
        await expect(draft).to_have_count(0)
        await page.goto(f"{url}/?{urlencode({'thread': thread})}")
        await expect(revised).to_be_visible()
        await expect(draft).to_have_count(0)
        assert len(model.calls) == 2
        assert str(model.calls[1].input).count("Change course") == 1


async def main() -> None:
    with TemporaryDirectory(prefix="turnspan-browser-native-") as directory:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                context = await browser.new_context()
                await check_live_input(
                    Path(directory) / "steering.db", await context.new_page()
                )
                await check_browser_error(
                    Path(directory) / "failure.db", await context.new_page()
                )
                await check_browser(
                    Path(directory) / "turnspan.db", await context.new_page()
                )
            finally:
                await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
    print(
        "ChatKit browser passed live corrections, error correlation, failed and successful retries, restarts, competing turns, and deletion."
    )
