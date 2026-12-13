import asyncio
from datetime import UTC, datetime

import pytest
from agents import Agent

from tests._types import RequestContext
from tests.helpers.mock_store import seed_thread
from turnspan.actions import IncomingAction
from turnspan.errors import ConflictError, NotFoundError
from turnspan.events import SyncCustomActionResponse
from turnspan.models import ThreadMetadata, WidgetItem
from turnspan.operations import RunWidgetAction
from turnspan.server import Server
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ThreadStore
from turnspan.store_checks import check_widget_store
from turnspan.turns import PreviewWidget, ReplaceWidget
from turnspan.widgets import Card, Text


def card(label: str):
    return Card(children=[Text(value=label)]).build()


async def test_sync_widget_replacements_are_atomic_across_server_instances(tmp_path):
    owner = RequestContext(user_id="alpha")
    path = tmp_path / "chat.sqlite3"
    store = SQLiteThreadStore[RequestContext](path)
    thread = ThreadMetadata(id="thread", created_at=datetime.now(UTC))
    await seed_thread(store, thread, owner)
    widget = WidgetItem(
        id="widget",
        thread_id=thread.id,
        created_at=datetime.now(UTC),
        widget=card("Draft"),
    )
    await store.add_thread_item(thread.id, widget, owner)
    ready = asyncio.Barrier(2)

    async def edit(_thread, action, sender, _context):
        assert sender is not None and sender.widget == card("Draft")
        await ready.wait()
        return ReplaceWidget(sender, card(action.payload))

    agent = Agent(name="unused")
    request = RunWidgetAction(
        thread_id=thread.id,
        item_id=widget.id,
        action=IncomingAction(type="edit", payload="A"),
    )
    peer = SQLiteThreadStore[RequestContext](path)
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            Server(agent, store=store, sync_actions={"edit": edit}).execute(
                request, owner
            ),
            Server(agent, store=peer, sync_actions={"edit": edit}).execute(
                request.model_copy(
                    update={"action": IncomingAction(type="edit", payload="B")}
                ),
                owner,
            ),
            return_exceptions=True,
        )
    (winner,) = [
        value for value in results if isinstance(value, SyncCustomActionResponse)
    ]
    assert sum(isinstance(value, ConflictError) for value in results) == 1
    reopened = SQLiteThreadStore[RequestContext](path)
    saved, revision = await reopened.load_widget_for_action(thread.id, widget.id, owner)
    assert saved == winner.updated_item
    assert saved.widget in (card("A"), card("B"))
    assert saved.created_at == widget.created_at
    assert revision

    async def preview(_thread, _action, sender, _context):
        return PreviewWidget(sender, card("Draft preview"))

    server = Server(agent, store=reopened, sync_actions={"edit": preview})
    previewed = await server.execute(request, owner)
    assert isinstance(previewed, SyncCustomActionResponse)
    assert isinstance(previewed.updated_item, WidgetItem)
    assert previewed.updated_item.widget == card("Draft preview")
    assert await reopened.load_widget_for_action(thread.id, widget.id, owner) == (
        saved,
        revision,
    )

    with pytest.raises(NotFoundError):
        await server.execute(request, RequestContext(user_id="other"))


async def test_widget_revisions_survive_content_aba_and_prevent_stale_turn_writes(
    tmp_path,
):
    context = RequestContext(user_id="owner")
    store = SQLiteThreadStore[RequestContext](tmp_path / "chat.db")
    thread = ThreadMetadata(id="t", created_at=datetime.now(UTC))
    widget = WidgetItem(
        id="w", thread_id="t", created_at=datetime.now(UTC), widget=card("A")
    )
    await seed_thread(store, thread, context)
    await store.add_thread_item(thread.id, widget, context)
    _, original = await store.load_widget_for_action(thread.id, widget.id, context)
    await store.save_item(
        thread.id, widget.model_copy(update={"widget": card("B")}), context
    )
    await store.save_item(thread.id, widget, context)
    with pytest.raises(ConflictError):
        await store.replace_widget_if_current(
            thread.id, widget.id, card("C"), context, expected_revision=original
        )

    await store.begin_turn(thread.id, "first", context)
    await store.start_turn(thread.id, "first", context)
    _, revision = await store.load_widget_for_action(thread.id, widget.id, context)
    await store.begin_turn(thread.id, "successor", context)
    with pytest.raises(ConflictError):
        await store.replace_widget_if_current(
            thread.id,
            widget.id,
            card("C"),
            context,
            expected_revision=revision,
            turn_id="first",
        )
    assert await store.load_widget_for_action(thread.id, widget.id, context) == (
        widget,
        revision,
    )


async def test_packaged_widget_store_contract(tmp_path):
    path = tmp_path / "contract.db"
    await check_widget_store(
        SQLiteThreadStore[RequestContext](path),
        RequestContext(user_id="owner"),
        other_context=RequestContext(user_id="other"),
        peer=SQLiteThreadStore(path),
    )


async def test_widget_store_check_supports_request_contexts_without_deletion(tmp_path):
    class WidgetStore(SQLiteThreadStore[RequestContext]):
        delete_thread = ThreadStore.delete_thread

        async def replace_widget_if_current(
            self, thread_id, item_id, widget, context, **kwargs
        ):
            requests.append(context)
            return await super().replace_widget_if_current(
                thread_id, item_id, widget, context, **kwargs
            )

    requests: list[RequestContext] = []
    owner = RequestContext(user_id="owner")
    await check_widget_store(
        WidgetStore(tmp_path / "widgets.db"),
        owner,
        other_context=RequestContext(user_id="other"),
        context_factory=lambda template: RequestContext(user_id=template.user_id),
        check_thread_deletion=False,
    )
    first, second = requests
    assert first is not second and first is not owner and second is not owner
    assert first.user_id == second.user_id == owner.user_id
