from uuid import uuid4

from tests._types import RequestContext
from turnspan.attachments import ReadyAttachment
from turnspan.models import Attachment, ThreadMetadata
from turnspan.sqlite import SQLiteThreadStore
from turnspan.store import ThreadStore
from turnspan.turns import TurnOutcome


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
