"""Convert newly admitted user messages and forms into native model input."""

from collections.abc import Sequence
from inspect import cleandoc
from typing import assert_never

from openai.types.responses import (
    ResponseInputItemParam,
    ResponseInputTextContentParam,
    ResponseMediaUserMessageParam,
    ResponseUserInputContentParam,
)

from .models import (
    Attachment,
    StructuredInputItem,
    UserMessageItem,
    UserMessageTagContent,
    UserMessageTextContent,
)


def _user_message(
    text: str, parts: Sequence[ResponseUserInputContentParam] = ()
) -> ResponseMediaUserMessageParam:
    return ResponseMediaUserMessageParam(
        type="message",
        role="user",
        content=[ResponseInputTextContentParam(type="input_text", text=text), *parts],
    )


class InputConverter:
    """Convert one admitted user message or submitted form to native agent input.

    Override attachment and tag resolution for your application's authorized
    resources. The server constructs this converter with the request context.
    """

    async def convert(
        self, item: UserMessageItem | StructuredInputItem
    ) -> list[ResponseInputItemParam]:
        if isinstance(item, UserMessageItem):
            return await self.user_message_to_input(item)
        return [await self.structured_input_to_input(item)]

    async def attachment_to_message_content(
        self, attachment: Attachment
    ) -> ResponseUserInputContentParam:
        """
        Convert an attachment in a user message into a message content part to send to the model.
        Required when attachments are enabled.
        """
        raise NotImplementedError(
            "An Attachment was included in a UserMessageItem but InputConverter.attachment_to_message_content was not implemented"
        )

    async def tag_to_message_content(
        self, tag: UserMessageTagContent
    ) -> ResponseUserInputContentParam:
        """
        Convert a tag in a user message into a message content part to send to the model as context.
        Required when tags are used.
        """
        raise NotImplementedError(
            "A Tag was included in a UserMessageItem but InputConverter.tag_to_message_content is not implemented"
        )

    async def structured_input_to_input(
        self, item: StructuredInputItem
    ) -> ResponseInputItemParam:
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
        return _user_message(text)

    async def user_message_to_input(
        self, item: UserMessageItem
    ) -> list[ResponseInputItemParam]:
        # Build the user text exactly as typed, rendering tags as @key
        message_text_parts: list[str] = []
        # Resolve each displayed tag once, in the order the user mentioned it.
        tags: dict[str, UserMessageTagContent] = {}

        for part in item.content:
            if isinstance(part, UserMessageTextContent):
                message_text_parts.append(part.text)
            elif isinstance(part, UserMessageTagContent):
                message_text_parts.append(f"@{part.text}")
                tags.setdefault(part.id, part)
            else:
                assert_never(part)

        attachments = [
            await self.attachment_to_message_content(a) for a in item.attachments
        ]
        items: list[ResponseInputItemParam] = [
            _user_message("".join(message_text_parts), attachments)
        ]
        if item.quoted_text:
            items.append(
                _user_message(
                    f"The user is referring to this in particular: \n{item.quoted_text}"
                )
            )

        if tags:
            tag_content = [
                await self.tag_to_message_content(tag) for tag in tags.values()
            ]
            items.append(
                _user_message(
                    cleandoc("""
                        # User-provided context for @-mentions
                        - When referencing resolved entities, use their canonical names **without** '@'.
                        - The '@' form appears only in user text and should not be echoed.
                    """),
                    tag_content,
                )
            )

        return items
