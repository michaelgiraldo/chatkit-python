from uuid import uuid4

from chatkit.attachments import ReadyAttachment
from chatkit.models import Attachment, ThreadMetadata
from chatkit.store import ThreadStore
from chatkit.turns import TurnOutcome
from docs.examples.sqlite_thread_store import SQLiteThreadStore
from tests._types import RequestContext


class SQLiteStore(SQLiteThreadStore[RequestContext]):
    async def save_attachment(
        self, attachment: Attachment, context: RequestContext
    ) -> None:
        await self.create_attachment_record(
            ReadyAttachment(attachment=attachment, file_reference=attachment.id),
            context,
        )

    async def load_attachment(
        self, attachment_id: str, context: RequestContext
    ) -> Attachment:
        return (await self.load_attachment_record(attachment_id, context)).attachment


async def seed_thread[TContext](
    store: ThreadStore[TContext], thread: ThreadMetadata, context: TContext
) -> None:
    turn_id = str(uuid4())
    await store.begin_turn(thread.id, turn_id, context, create_thread=thread)
    await store.finish_turn(thread.id, turn_id, TurnOutcome.CANCELLED, context)
