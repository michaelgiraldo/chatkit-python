"""Parse ChatKit requests and encode responses at a transport boundary."""

from typing import assert_never

from pydantic import BaseModel, TypeAdapter, ValidationError

from . import operations, requests
from ._browser_output import (
    browser_event,
    browser_thread,
    browser_widget_response,
    check_visible_items,
)
from .errors import InvalidRequestError
from .events import StreamEvent, SyncCustomActionResponse, ThreadStreamEvent
from .models import (
    Attachment,
    FileAttachment,
    ImageAttachment,
    Page,
    Thread,
    ThreadItem,
    ThreadMetadata,
    TranscriptionResult,
)
from .requests import ChatKitReq

_request_adapter = TypeAdapter[ChatKitReq](ChatKitReq)


class EmptyResult(BaseModel):
    """An acknowledgement without response fields."""


type BrowserReply = (
    Thread
    | Page[Thread]
    | Page[ThreadItem]
    | Attachment
    | TranscriptionResult
    | SyncCustomActionResponse
    | EmptyResult
)


type BrowserMessage = BrowserReply | ThreadStreamEvent


def parse_request(body: str | bytes | bytearray) -> ChatKitReq:
    """Decode JSON into a validated ChatKit request."""
    try:
        return _request_adapter.validate_json(body)
    except ValidationError as error:
        raise InvalidRequestError(error) from error


def to_operation(request: ChatKitReq) -> operations.Operation:
    """Remove the browser envelope before dispatching to the conversation server."""
    match request:
        case (
            requests.ThreadsCreateReq(params=params)
            | requests.ThreadsAddUserMessageReq(params=params)
            | requests.ThreadsAddClientToolOutputReq(params=params)
            | requests.ThreadsAddStructuredInputReq(params=params)
            | requests.ThreadsRetryAfterItemReq(params=params)
            | requests.ThreadsGetByIdReq(params=params)
            | requests.ThreadsListReq(params=params)
            | requests.ItemsListReq(params=params)
            | requests.ItemsFeedbackReq(params=params)
            | requests.AttachmentsCreateReq(params=params)
            | requests.AttachmentsDeleteReq(params=params)
            | requests.ThreadsUpdateReq(params=params)
            | requests.ThreadsDeleteReq(params=params)
            | requests.InputTranscribeReq(params=params)
        ):
            return params
        case requests.ThreadsCustomActionReq(params=params):
            return operations.StreamWidgetAction(
                thread_id=params.thread_id, item_id=params.item_id, action=params.action
            )
        case requests.ThreadsSyncCustomActionReq(params=params):
            return operations.RunWidgetAction(
                thread_id=params.thread_id, item_id=params.item_id, action=params.action
            )
        case _:
            assert_never(request)


def encode_message(message: BrowserMessage) -> bytes:
    """Encode a public ChatKit reply or event in its JSON wire format."""
    message = _public_message(message)
    return message.model_dump_json(
        by_alias=True,
        exclude_none=True,
        context={"exclude_metadata": True, "browser_wire": True},
    ).encode("utf-8")


def _public_message(message: BrowserMessage) -> BrowserMessage:
    match message:
        case Thread():
            return browser_thread(message)
        case Page():
            items = message.data
            public_threads = [
                browser_thread(item)
                for item in items
                if isinstance(item, ThreadMetadata)
            ]
            if public_threads:
                if len(public_threads) != len(items):
                    raise ValueError("A browser page must contain one kind of record.")
                return Page[Thread](
                    data=public_threads, has_more=message.has_more, after=message.after
                )
            check_visible_items(
                item for item in items if not isinstance(item, ThreadMetadata)
            )
            return message
        case SyncCustomActionResponse():
            return browser_widget_response(message)
        case (
            FileAttachment() | ImageAttachment() | TranscriptionResult() | EmptyResult()
        ):
            return message
        case _ if isinstance(message, StreamEvent):
            public_event = browser_event(message, set())
            if public_event is None:
                raise ValueError(
                    "A private thread item cannot be encoded for the browser."
                )
            return public_event
        case _:
            raise TypeError("Expected a public ChatKit reply or event.")


def encode_sse(event: ThreadStreamEvent) -> bytes:
    """Encode one ChatKit event as a Server-Sent Event frame."""
    return b"data: " + encode_message(event) + b"\n\n"
