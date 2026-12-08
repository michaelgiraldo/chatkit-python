import json
from collections.abc import Sequence
from inspect import cleandoc
from typing import NotRequired, TypedDict, assert_never, cast

from openai.types.responses import (
    EasyInputMessageParam,
    ResponseInputContentParam,
    ResponseInputImageParam,
    ResponseInputItemParam,
    ResponseInputMessageContentListParam,
    ResponseInputTextParam,
)
from openai.types.responses.response_input_item_param import Message

from ._openai_continuation import ResponsesContinuation, decode_continuation
from .models import (
    AssistantMessageItem,
    Attachment,
    ClientToolCallItem,
    EndOfTurnItem,
    GeneratedImageItem,
    HiddenContextItem,
    SDKHiddenContextItem,
    StructuredInputItem,
    Task,
    TaskItem,
    ThreadItem,
    UserMessageItem,
    UserMessageTagContent,
    UserMessageTextContent,
    WidgetItem,
    WorkflowItem,
)
from .turns import ClientToolTurn


class ClientToolRunInput(TypedDict):
    """Native model input and its optional provider context."""

    input: list[ResponseInputItemParam]
    previous_response_id: NotRequired[str]
    conversation_id: NotRequired[str]


def prepare_client_tool_run(
    turn: ClientToolTurn,
    *,
    conversation_id: str | None = None,
) -> ClientToolRunInput:
    """Prepare a completed client tool's input and matching OpenAI context.

    Pass the result to the runner as keyword arguments. A local continuation
    replays its native input. An OpenAI-managed continuation sends function
    outputs with the saved response ID, or the app's authorized conversation ID.
    """
    item = turn.tool_call
    invocation = turn.invocation
    if item.status != "completed" or invocation.continuation_turn_id is None:
        raise ValueError("Complete the client tool before preparing its continuation")
    if (item.id, item.thread_id) != (invocation.item_id, invocation.thread_id):
        raise ValueError("The client tool result and private invocation must match")
    if invocation.model_continuation is None:
        raise ValueError("This client tool has no captured native model continuation")

    continuation = decode_continuation(invocation.model_continuation)
    if conversation_id is not None and (
        not conversation_id or not isinstance(continuation, ResponsesContinuation)
    ):
        raise ValueError("A conversation ID requires an OpenAI-managed continuation.")

    items = continuation.items
    matching_outputs = [
        value
        for value in items
        if value.get("type") == "function_call_output"
        and value.get("call_id") == invocation.call_id
    ]
    if len(matching_outputs) != 1:
        raise ValueError(
            "The model continuation must contain exactly one matching output"
        )
    matching_outputs[0]["output"] = json.dumps(item.output, allow_nan=False)
    native_input = cast(list[ResponseInputItemParam], items)
    if conversation_id is not None:
        return {"input": native_input, "conversation_id": conversation_id}
    if isinstance(continuation, ResponsesContinuation):
        return {"input": native_input, "previous_response_id": continuation.response_id}
    return {"input": native_input}


def _text_message(text: str) -> Message:
    return Message(
        type="message",
        role="user",
        content=[ResponseInputTextParam(type="input_text", text=text)],
    )


def _hidden_context_message(content: str) -> Message:
    return _text_message(
        "Hidden context for the agent (not shown to the user):\n"
        f"<HiddenContext>\n{content}\n</HiddenContext>"
    )


def _task_message(task: Task) -> Message | None:
    if task.type != "custom":
        return None
    description = ": ".join(value for value in (task.title, task.content) if value)
    if not description:
        return None
    return _text_message(
        "A message was displayed to the user that the following task was performed:\n"
        f"<Task>\n{description}\n</Task>"
    )


class ThreadItemConverter:
    """
    Converts thread items to Agent SDK input items.
    Widgets, Tasks, and Workflows have default conversions but can be customized.
    Attachments, Tags, and HiddenContextItems require custom handling based on the use case.
    Other item types are converted automatically.
    """

    async def attachment_to_message_content(
        self, attachment: Attachment
    ) -> ResponseInputContentParam:
        """
        Convert an attachment in a user message into a message content part to send to the model.
        Required when attachments are enabled.
        """
        raise NotImplementedError(
            "An Attachment was included in a UserMessageItem but Converter.attachment_to_message_content was not implemented"
        )

    async def tag_to_message_content(
        self, tag: UserMessageTagContent
    ) -> ResponseInputContentParam:
        """
        Convert a tag in a user message into a message content part to send to the model as context.
        Required when tags are used.
        """
        raise NotImplementedError(
            "A Tag was included in a UserMessageItem but Converter.tag_to_message_content is not implemented"
        )

    async def generated_image_to_input(
        self, item: GeneratedImageItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Convert a GeneratedImageItem into input item(s) to send to the model.
        Override this method to customize the conversion of generated images, such as when your
        generated image url is not publicly reachable.
        """
        if not item.image:
            return None

        return Message(
            type="message",
            content=[
                ResponseInputTextParam(
                    type="input_text",
                    text="The following image was generated by the agent.",
                ),
                ResponseInputImageParam(
                    type="input_image",
                    detail="auto",
                    image_url=item.image.url,
                ),
            ],
            role="user",
        )

    async def hidden_context_to_input(
        self, item: HiddenContextItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Convert a HiddenContextItem into input item(s) to send to the model.
        Required to override when HiddenContextItems with non-string content are used.
        """
        if not isinstance(item.content, str):
            raise NotImplementedError(
                "HiddenContextItems with non-string content were present in a user message but a Converter.hidden_context_to_input was not implemented"
            )

        return _hidden_context_message(item.content)

    async def sdk_hidden_context_to_input(
        self, item: SDKHiddenContextItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Convert a SDKHiddenContextItem into input item to send to the model.
        This is used by the ChatKit Python SDK for storing additional context
        for internal operations.
        Override if you want to wrap the content in a different format.
        """
        return _hidden_context_message(item.content)

    async def task_to_input(
        self, item: TaskItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Convert a TaskItem into input item(s) to send to the model.
        """
        return _task_message(item.task)

    async def structured_input_to_input(
        self, item: StructuredInputItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Convert a StructuredInputItem into input item(s) to send to the model.
        """
        lines = []
        for question in item.inputs:
            answer = question.answer
            if answer is None:
                lines.append(f"- {question.question}: unanswered")
            elif answer.skipped:
                lines.append(f"- {question.question}: skipped")
            else:
                lines.append(f"- {question.question}: {', '.join(answer.values)}")

        text = (
            "A structured input request was displayed to the user with the following "
            f"status: {item.status}\n<StructuredInput>\n"
            + "\n".join(lines)
            + "\n</StructuredInput>"
        )
        return _text_message(text)

    async def workflow_to_input(
        self, item: WorkflowItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Describe visible custom workflow tasks as model input.
        """
        messages: list[ResponseInputItemParam] = []
        for task in item.workflow.tasks:
            message = _task_message(task)
            if message is not None:
                messages.append(message)
        return messages

    async def widget_to_input(
        self, item: WidgetItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """
        Convert a WidgetItem into input item(s) to send to the model.
        By default, WidgetItems converted to a text description with a JSON representation of the widget.
        """
        return _text_message(
            f"The following graphical UI widget (id: {item.id}) was displayed to the user:"
            + item.widget.model_dump_json(exclude_unset=True, exclude_none=True)
        )

    async def user_message_to_input(
        self, item: UserMessageItem, is_last_message: bool = True
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        # Build the user text exactly as typed, rendering tags as @key
        message_text_parts: list[str] = []
        # Resolve each displayed tag once, in the order the user mentioned it.
        tags: dict[str, UserMessageTagContent] = {}

        for part in item.content:
            if isinstance(part, UserMessageTextContent):
                message_text_parts.append(part.text)
            elif isinstance(part, UserMessageTagContent):
                message_text_parts.append(f"@{part.text}")
                tags.setdefault(part.text, part)
            else:
                assert_never(part)

        user_text_item = Message(
            role="user",
            type="message",
            content=[
                ResponseInputTextParam(
                    type="input_text", text="".join(message_text_parts)
                ),
                *[
                    await self.attachment_to_message_content(a)
                    for a in item.attachments
                ],
            ],
        )

        context_items: list[ResponseInputItemParam] = []
        if item.quoted_text and is_last_message:
            context_items.append(
                _text_message(
                    f"The user is referring to this in particular: \n{item.quoted_text}"
                )
            )

        if tags:
            tag_content: ResponseInputMessageContentListParam = [
                await self.tag_to_message_content(tag) for tag in tags.values()
            ]
            context_items.append(
                Message(
                    role="user",
                    type="message",
                    content=[
                        ResponseInputTextParam(
                            type="input_text",
                            text=cleandoc("""
                                # User-provided context for @-mentions
                                - When referencing resolved entities, use their canonical names **without** '@'.
                                - The '@' form appears only in user text and should not be echoed.
                            """).strip(),
                        ),
                        *tag_content,
                    ],
                )
            )

        return [user_text_item, *context_items]

    async def assistant_message_to_input(
        self, item: AssistantMessageItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        message = EasyInputMessageParam(
            type="message",
            content="".join(part.text for part in item.content),
            role="assistant",
        )
        if item.phase is not None:
            message["phase"] = item.phase
        return message

    async def client_tool_call_to_input(
        self, item: ClientToolCallItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        """Skip browser tool display records. Use prepare_client_tool_run to resume."""
        return None

    async def end_of_turn_to_input(
        self, item: EndOfTurnItem
    ) -> ResponseInputItemParam | list[ResponseInputItemParam] | None:
        # Only used for UI hints - you shouldn't need to override this
        return None

    async def _thread_item_to_input_item(
        self,
        item: ThreadItem,
        is_last_message: bool = True,
    ) -> list[ResponseInputItemParam]:
        match item:
            case UserMessageItem():
                converted = await self.user_message_to_input(item, is_last_message)
            case AssistantMessageItem():
                converted = await self.assistant_message_to_input(item)
            case ClientToolCallItem():
                converted = await self.client_tool_call_to_input(item)
            case EndOfTurnItem():
                converted = await self.end_of_turn_to_input(item)
            case WidgetItem():
                converted = await self.widget_to_input(item)
            case WorkflowItem():
                converted = await self.workflow_to_input(item)
            case TaskItem():
                converted = await self.task_to_input(item)
            case StructuredInputItem():
                converted = await self.structured_input_to_input(item)
            case HiddenContextItem():
                converted = await self.hidden_context_to_input(item)
            case SDKHiddenContextItem():
                converted = await self.sdk_hidden_context_to_input(item)
            case GeneratedImageItem():
                converted = await self.generated_image_to_input(item)
            case _:
                assert_never(item)

        if converted is None:
            return []
        return converted if isinstance(converted, list) else [converted]

    async def to_agent_input(
        self,
        thread_items: Sequence[ThreadItem] | ThreadItem,
    ) -> list[ResponseInputItemParam]:
        # Snapshot the sequence before awaiting application converters.
        items = (
            tuple(thread_items)
            if isinstance(thread_items, Sequence)
            else (thread_items,)
        )
        last_index = len(items) - 1
        output: list[ResponseInputItemParam] = []
        for index, item in enumerate(items):
            output.extend(
                await self._thread_item_to_input_item(
                    item, is_last_message=index == last_index
                )
            )
        return output


_DEFAULT_CONVERTER = ThreadItemConverter()


async def simple_to_agent_input(
    thread_items: Sequence[ThreadItem] | ThreadItem,
) -> list[ResponseInputItemParam]:
    """Helper that converts thread items using the default ThreadItemConverter."""
    return await _DEFAULT_CONVERTER.to_agent_input(thread_items)
