"""Upload preparation and verified attachment records for ChatKit apps."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from ._request import failure_stage
from .diagnostics import Stage
from .errors import ConflictError, NotFoundError
from .models import Attachment, AttachmentUploadDescriptor


@dataclass(frozen=True, slots=True)
class UploadRequest:
    name: str
    size: int
    mime_type: str


@dataclass(frozen=True, slots=True)
class PreparedUpload:
    """An attachment record and instructions to send only to the uploader."""

    attachment: Attachment
    target: AttachmentUploadDescriptor

    def __post_init__(self) -> None:
        if not isinstance(self.target, AttachmentUploadDescriptor):
            raise TypeError("A prepared upload needs an upload target.")


class PendingAttachment(BaseModel):
    state: Literal["pending"] = "pending"
    attachment: Attachment


class ReadyAttachment(BaseModel):
    state: Literal["ready"] = "ready"
    attachment: Attachment
    file_reference: str = Field(min_length=1)


class DeletingAttachment(BaseModel):
    """An attachment reserved for cleanup and unavailable to new messages."""

    state: Literal["deleting"] = "deleting"
    attachment: Attachment
    claim_id: str = Field(min_length=1, repr=False)


type AttachmentRecord = Annotated[
    PendingAttachment | ReadyAttachment | DeletingAttachment,
    Field(discriminator="state"),
]


class AttachmentRecordStore[TContext = Any](ABC):
    """Store attachment records in the same transaction as message admission."""

    @abstractmethod
    async def create_attachment_record(
        self, record: PendingAttachment | ReadyAttachment, context: TContext
    ) -> None:
        """Insert a fresh owner-scoped record. Reject an existing ID."""

    @abstractmethod
    async def load_attachment_record(
        self, attachment_id: str, context: TContext
    ) -> AttachmentRecord:
        """Read the caller's record or raise NotFoundError."""

    @abstractmethod
    async def begin_attachment_deletion(
        self, attachment_id: str, context: TContext
    ) -> DeletingAttachment:
        """Atomically claim the caller's attachment or return its existing claim.

        Raise `NotFoundError` for an unavailable record. Serialize with message
        admission and reject the claimed attachment in subsequent admission.
        """

    @abstractmethod
    async def finish_attachment_deletion(
        self, attachment_id: str, claim_id: str, context: TContext
    ) -> None:
        """Remove only the caller's matching deletion claim after file cleanup.

        A missing or different claim has no effect.
        """


class AttachmentFileStore[TContext = Any](ABC):
    @abstractmethod
    async def verify_upload(
        self, attachment: Attachment, context: TContext
    ) -> str | None:
        """Return an immutable reference to verified bytes, or None if unavailable."""

    @abstractmethod
    async def delete_attachment(self, attachment_id: str, context: TContext) -> None:
        """Delete an authorized file idempotently, including concurrent retries.

        Use a fresh attachment ID for each upload. Delayed cleanup may run even
        after another attempt has removed the record.
        """


@dataclass(frozen=True, kw_only=True, slots=True)
class AttachmentService[TContext = Any]:
    """Coordinate upload setup, readiness, and file cleanup."""

    files: AttachmentFileStore[TContext]
    prepare_upload: (
        Callable[[UploadRequest, TContext], Awaitable[PreparedUpload]] | None
    ) = None

    async def resolve(
        self,
        records: AttachmentRecordStore[TContext],
        attachment_id: str,
        context: TContext,
    ) -> ReadyAttachment:
        record = await records.load_attachment_record(attachment_id, context)
        if isinstance(record, ReadyAttachment):
            return record
        if isinstance(record, DeletingAttachment):
            raise ConflictError("The attachment is being deleted.")
        with failure_stage(Stage.VERIFY_UPLOAD):
            reference = await self.files.verify_upload(record.attachment, context)
        if not reference:
            raise ConflictError("The attachment upload is not complete.")
        return ReadyAttachment(attachment=record.attachment, file_reference=reference)


def bind_attachment(
    record: AttachmentRecord,
    verified: ReadyAttachment,
    attachment: Attachment,
    thread_id: str,
) -> ReadyAttachment:
    """Check the verified record and bind it inside the admission transaction."""
    if record.attachment.thread_id not in (None, thread_id):
        raise NotFoundError("Attachment is unavailable.")
    if isinstance(record, DeletingAttachment):
        raise ConflictError("The attachment is being deleted.")
    if record.attachment != verified.attachment or (
        isinstance(record, ReadyAttachment)
        and record.file_reference != verified.file_reference
    ):
        raise ConflictError("The attachment changed before the turn was accepted.")
    if (
        attachment.id != record.attachment.id
        or attachment.upload_descriptor is not None
    ):
        raise ValueError("The message must use the verified attachment.")
    return ReadyAttachment(
        attachment=attachment.model_copy(update={"thread_id": thread_id}),
        file_reference=verified.file_reference,
    )
