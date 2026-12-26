"""Typed commands and payloads for the ChatKit conversation server."""

import base64
from typing import Annotated, Any, Literal, TypeIs

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from . import actions, models
from .errors import InvalidOperationError

_MAX_AUDIO_BYTES = 25_000_000
# ChatKit requests up to 9,999 records. Return a bounded page with a
# continuation cursor instead of rejecting the history operation.
type _PageSize = Annotated[
    int, Field(ge=1, strict=True), AfterValidator(lambda n: min(n, 100))
]


class ReadThread(BaseModel):
    """Parameters for retrieving a thread by id."""

    thread_id: str


class CreateThread(BaseModel):
    """User input required to create a thread."""

    input: models.UserMessageInput


class ListThreads(BaseModel):
    """Pagination parameters for listing threads."""

    limit: _PageSize | None = None
    order: Literal["asc", "desc"] = "desc"
    after: str | None = None


class AddUserMessage(BaseModel):
    """Parameters for adding a user message to a thread."""

    input: models.UserMessageInput
    thread_id: str


class ClientToolCallbackResult(BaseModel):
    """Output for one exact client tool invocation."""

    model_config = ConfigDict(extra="forbid")

    item_id: Annotated[str, Field(min_length=1, pattern=r"\S")]
    output: Any


class ResumeClientTool(BaseModel):
    """Parameters for recording tool output in a thread."""

    thread_id: str
    result: ClientToolCallbackResult


class StructuredInputAnswerSubmission(BaseModel):
    """Client-submitted answer for a structured input."""

    values: list[str] = Field(default_factory=list)
    """Text answer values submitted for the structured input."""
    skipped: bool = False
    """Whether this structured input answer was skipped."""


class StructuredInputSubmission(BaseModel):
    """Client-submitted answers for a pending structured input item."""

    status: Literal["answered", "skipped"] = "answered"
    """Overall status for the structured input submission."""
    answers: dict[str, StructuredInputAnswerSubmission] = Field(default_factory=dict)
    """Answers keyed by structured input id."""


class SubmitForm(BaseModel):
    """Parameters for adding structured input to a thread."""

    thread_id: str
    item_id: str
    input: StructuredInputSubmission


class ThreadCustomActionParams(BaseModel):
    """Parameters describing the custom action to execute."""

    thread_id: str
    item_id: str | None = None
    action: actions.IncomingAction


class RetryResponse(BaseModel):
    """Parameters specifying which item to retry."""

    thread_id: str
    item_id: str


class RecordFeedback(BaseModel):
    """Parameters describing feedback targets and sentiment."""

    thread_id: str
    item_ids: list[str]
    kind: models.FeedbackKind


class DeleteAttachment(BaseModel):
    """Parameters identifying an attachment to delete."""

    attachment_id: str


class PrepareAttachmentUpload(BaseModel):
    """Metadata needed to initialize an attachment."""

    name: str
    size: int = Field(ge=0, strict=True)
    mime_type: str


class TranscribeAudio(BaseModel):
    """Parameters for speech transcription."""

    audio_base64: str = Field(
        min_length=4, max_length=4 * ((_MAX_AUDIO_BYTES + 2) // 3)
    )
    """Base64-encoded audio bytes."""

    mime_type: str
    """Raw MIME type for the audio payload, e.g. "audio/webm;codecs=opus"."""

    def _decode_audio(self) -> bytes:
        try:
            decoded = base64.b64decode(self.audio_base64, validate=True)
        except ValueError as error:
            raise InvalidOperationError.public(
                "Audio must be Base64 encoded."
            ) from error
        # The final four characters can represent one, two or three bytes.
        if len(decoded) > _MAX_AUDIO_BYTES:
            raise InvalidOperationError.public(
                "Audio exceeds the transcription size limit."
            )
        return decoded


class ListThreadItems(BaseModel):
    """Pagination parameters for listing thread items."""

    thread_id: str
    limit: _PageSize | None = None
    order: Literal["asc", "desc"] = "desc"
    after: str | None = None


class RenameThread(BaseModel):
    """Parameters for updating a thread's properties."""

    thread_id: str
    title: str


class DeleteThread(BaseModel):
    """Parameters identifying a thread to delete."""

    thread_id: str


class StreamWidgetAction(ThreadCustomActionParams):
    """Open a response turn for a widget action."""


class RunWidgetAction(ThreadCustomActionParams):
    """Return one immediate result for a widget action."""


StreamingOperation = (
    CreateThread
    | AddUserMessage
    | ResumeClientTool
    | SubmitForm
    | RetryResponse
    | StreamWidgetAction
)
type ImmediateOperation = (
    ReadThread
    | ListThreads
    | ListThreadItems
    | RecordFeedback
    | PrepareAttachmentUpload
    | DeleteAttachment
    | RenameThread
    | DeleteThread
    | TranscribeAudio
    | RunWidgetAction
)
type Operation = StreamingOperation | ImmediateOperation


def is_streaming_operation(operation: Operation) -> TypeIs[StreamingOperation]:
    return isinstance(operation, StreamingOperation)
