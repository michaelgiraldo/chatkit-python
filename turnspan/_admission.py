"""Resolve and admit a streaming command before a delivery can start.

Each command returns an unstarted execution or a read-only receipt. Only the
server opens a stream, and only its first reader can try to claim the turn.
"""

import json
import logging
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, assert_never
from uuid import uuid4

from pydantic import JsonValue, TypeAdapter

from . import operations
from ._browser_output import browser_thread
from ._client_tools import require_client_tool_store
from ._lifecycle import admission
from ._recovery import public_stream_errors
from ._request import failure_stage
from ._turn_execution import TurnExecution
from .attachments import ReadyAttachment
from .diagnostics import Stage, _command_name
from .errors import InvalidOperationError, UnsupportedOperationError
from .events import ThreadCreatedEvent, ThreadItemDoneEvent, ThreadStreamEvent
from .execution import OperationBinding, OperationReceipt
from .logger import log
from .models import (
    StructuredInputAnswer,
    StructuredInputItem,
    StructuredInputMultipleChoice,
    ThreadMetadata,
    UserMessageInput,
    UserMessageItem,
    UserMessageTagContent,
)
from .operations import StructuredInputSubmission
from .turns import (
    ClientToolTurn,
    RetryTurn,
    StructuredInputTurn,
    Turn,
    UserMessageTurn,
    WidgetActionTurn,
)

if TYPE_CHECKING:
    from .server import Server

_JSON_PAYLOAD = TypeAdapter(JsonValue)


def _bind_operation(
    operation: operations.CreateThread
    | operations.AddUserMessage
    | operations.StreamWidgetAction,
    key: str,
) -> OperationBinding:
    """Fingerprint typed inputs before assigning IDs or running application hooks."""
    if not isinstance(key, str) or not key.strip() or len(key) > 256:
        raise InvalidOperationError(
            "Use a nonblank operation key of up to 256 characters."
        )
    try:
        # Restrict Any fields to JSON. Coercing keys or special values to
        # strings could conflate distinct action arguments with one another.
        # Check before model_dump can discard fields from nested models.
        if isinstance(operation, operations.StreamWidgetAction):
            _JSON_PAYLOAD.validate_python(operation.action.payload, strict=True)
        else:
            for part in operation.input.content:
                if isinstance(part, UserMessageTagContent):
                    _JSON_PAYLOAD.validate_python(part.data, strict=True)
        payload = _JSON_PAYLOAD.validate_python(
            operation.model_dump(warnings="error"), strict=True
        )
        encoded = json.dumps(
            [_command_name(operation), payload],
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return OperationBinding(
            key_digest=sha256(key.encode()).hexdigest(),
            payload_digest=sha256(encoded.encode()).hexdigest(),
        )
    except TypeError, ValueError, RecursionError:
        raise InvalidOperationError(
            "Keyed operations require a valid key and JSON payload."
        ) from None


async def admit_operation[TContext](
    server: Server[TContext],
    request: operations.StreamingOperation,
    context: TContext,
    operation_key: str | None,
) -> TurnExecution[TContext] | OperationReceipt:
    binding = None
    if operation_key is not None:
        if not isinstance(
            request,
            (
                operations.CreateThread,
                operations.AddUserMessage,
                operations.StreamWidgetAction,
            ),
        ):
            raise InvalidOperationError(
                "This operation does not accept an operation key."
            )
        binding = _bind_operation(request, operation_key)
        # Keep the same input even if the caller mutates the command
        # while SQLite or a preparation hook is awaiting another task.
        request = request.model_copy(deep=True)
        with failure_stage(Stage.LOAD_OPERATION):
            prior = await server.store.load_operation(binding, context)
        if prior is not None:
            return prior

    turn_id = str(uuid4())
    match request:
        case operations.CreateThread() | operations.AddUserMessage():
            return await _admit_message(server, request, context, turn_id, binding)
        case operations.ResumeClientTool():
            store = require_client_tool_store(server.store)
            async with admission(
                store, request.thread_id, turn_id, context, Stage.CLAIM_CLIENT_TOOL
            ):
                thread, completed, invocation = await store.claim_client_tool(
                    request.thread_id,
                    request.result.item_id,
                    request.result.output,
                    context,
                    next_turn_id=turn_id,
                )

            if invocation.continuation_turn_id is None:
                raise ValueError("The store did not return a callback successor.")
            return TurnExecution(
                server,
                Turn(
                    thread,
                    ClientToolTurn(completed, invocation),
                    context,
                    id=invocation.continuation_turn_id,
                ),
            )

        case operations.SubmitForm():
            thread = await server._load_active_thread(request.thread_id, context)
            with failure_stage(Stage.LOAD_ITEM):
                item = await server.store.load_item(
                    request.thread_id,
                    request.item_id,
                    context=context,
                )
            if not isinstance(item, StructuredInputItem):
                raise InvalidOperationError.public(
                    "The requested item does not accept structured input."
                )

            updated_item = _apply_structured_input_submission(
                item,
                request.input,
            )
            async with admission(
                server.store, thread.id, turn_id, context, Stage.CLAIM_PENDING_ITEM
            ):
                successor = await server.store.claim_pending_item(
                    thread.id,
                    item,
                    updated_item,
                    context,
                    next_turn_id=turn_id,
                    submission=request.input,
                )
            if successor is None:
                raise ValueError("The store did not return a form successor.")
            return TurnExecution(
                server,
                Turn(thread, StructuredInputTurn(updated_item), context, id=successor),
            )

        case operations.RetryResponse():
            thread_metadata = await server._load_active_thread(
                request.thread_id, context
            )

            with failure_stage(Stage.LOAD_RETRY_TARGET):
                target = await server.store.load_retry_target(
                    thread_metadata.id, request.item_id, context
                )
            if target.message.attachments:
                server._require_attachments()
            # Resolve references once under the current caller, before staging
            # the candidate. Application code never holds the store lock.
            with failure_stage(Stage.CONVERT_INPUT):
                try:
                    prepared = await server._runtime.converter(context).convert(
                        target.message.model_copy(deep=True)
                    )
                except NotImplementedError:
                    raise UnsupportedOperationError.public(
                        "This message cannot be retried here. The conversation is unchanged."
                    ) from None
            async with admission(
                server.store, thread_metadata.id, turn_id, context, Stage.BEGIN_RETRY
            ):
                await server.store.begin_retry(
                    thread_metadata.id, turn_id, context, target=target
                )
            return TurnExecution(
                server,
                Turn(
                    thread_metadata,
                    RetryTurn(target.message, prepared),
                    context,
                    id=turn_id,
                ),
            )

        case operations.StreamWidgetAction():
            if request.action.type not in server._stream_actions:
                raise UnsupportedOperationError.public(
                    "This streaming action is unavailable."
                )
            thread_metadata = await server._load_active_thread(
                request.thread_id, context
            )

            sender, revision = await server._load_action_sender(request, context)

            async with admission(
                server.store, thread_metadata.id, turn_id, context, Stage.BEGIN_TURN
            ):
                prior = await server.store.begin_turn(
                    thread_metadata.id, turn_id, context, binding=binding
                )
            if prior is not None:
                return prior
            return TurnExecution(
                server,
                Turn(
                    thread_metadata,
                    WidgetActionTurn(
                        action=request.action, sender=sender, _revision=revision
                    ),
                    context,
                    id=turn_id,
                ),
            )

        case _:
            assert_never(request)


async def _admit_message[TContext](
    server: Server[TContext],
    request: operations.CreateThread | operations.AddUserMessage,
    context: TContext,
    turn_id: str,
    binding: OperationBinding | None,
) -> TurnExecution[TContext] | OperationReceipt:
    if isinstance(request, operations.CreateThread):
        with failure_stage(Stage.GENERATE_ID):
            thread_id = server.store.generate_thread_id(context)
        thread = ThreadMetadata(id=thread_id, created_at=datetime.now(UTC))
    else:
        thread = await server._load_active_thread(request.thread_id, context)
    item, verified = await _build_user_message_item(
        server, request.input, thread, context
    )
    async with admission(server.store, thread.id, turn_id, context, Stage.BEGIN_TURN):
        prior = await server.store.begin_turn(
            thread.id,
            turn_id,
            context,
            message=item,
            create_thread=thread
            if isinstance(request, operations.CreateThread)
            else None,
            verified_attachments=verified,
            binding=binding,
        )
    if prior is not None:
        return prior
    initial_events: list[ThreadStreamEvent] = []
    if isinstance(request, operations.CreateThread):
        initial_events.append(ThreadCreatedEvent(thread=browser_thread(thread)))
    initial_events.append(ThreadItemDoneEvent(item=item))
    return TurnExecution(
        server, Turn(thread, UserMessageTurn(item), context, id=turn_id), initial_events
    )


def _apply_structured_input_submission(
    item: StructuredInputItem,
    submission: StructuredInputSubmission,
) -> StructuredInputItem:
    # The store checks pending status or the original receipt in one transaction.
    updated_item = item.model_copy(deep=True)
    questions_by_id = {question.id: question for question in updated_item.inputs}
    submitted_question_ids = set(submission.answers)
    unknown_question_ids = submitted_question_ids.difference(questions_by_id)
    if unknown_question_ids:
        log(
            logging.WARNING,
            "Ignored %d unknown form question IDs",
            len(unknown_question_ids),
        )

    for question in updated_item.inputs:
        answer = submission.answers.get(question.id)

        if (
            submission.status == "skipped"
            or answer is None
            or answer.skipped
            or not answer.values
        ):
            question.answer = StructuredInputAnswer(skipped=True)
            continue

        values = answer.values
        if isinstance(question, StructuredInputMultipleChoice):
            if not question.multiple:
                values = values[:1]

        question.answer = StructuredInputAnswer(values=values)

    updated_item.status = submission.status
    return updated_item


async def _build_user_message_item[TContext](
    server: Server[TContext],
    input: UserMessageInput,
    thread: ThreadMetadata,
    context: TContext,
) -> tuple[UserMessageItem, tuple[ReadyAttachment, ...]]:
    verified = []
    if input.attachments:
        service, records = server._require_attachments()
        with failure_stage(Stage.RESOLVE_ATTACHMENT):
            for attachment_id in input.attachments:
                verified.append(await service.resolve(records, attachment_id, context))
    with failure_stage(Stage.GENERATE_ID):
        item_id = server.store.generate_item_id("message", thread, context)
    item = UserMessageItem(
        id=item_id,
        content=input.content,
        thread_id=thread.id,
        attachments=[
            record.attachment.model_copy(update={"thread_id": thread.id})
            for record in verified
        ],
        quoted_text=input.quoted_text,
        inference_options=input.inference_options,
        created_at=datetime.now(UTC),
    )
    identity = (item.id, item.thread_id, item.created_at)
    with failure_stage(Stage.PREPARE_USER_MESSAGE), public_stream_errors():
        prepared = (
            await server._prepare_user_message(
                thread.model_copy(deep=True), item.model_copy(deep=True), context
            )
            if server._prepare_user_message is not None
            else item
        )
        if (prepared.id, prepared.thread_id, prepared.created_at) != identity:
            raise ValueError("prepare_user_message must preserve message identity")
        if [attachment.id for attachment in prepared.attachments] != input.attachments:
            raise ValueError(
                "prepare_user_message must preserve verified attachment IDs"
            )
    return prepared, tuple(verified)
