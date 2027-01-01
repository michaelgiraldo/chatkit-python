"""Context and output formatters available to an application’s Agents SDK tools."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import wraps
from typing import (
    Annotated,
    Any,
    Literal,
)

from agents import InputGuardrail, StreamEvent
from agents.tool_context import ToolContext
from openai.types.responses.response_output_text import (
    AnnotationContainerFileCitation,
    AnnotationFileCitation,
    AnnotationURLCitation,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SkipValidation,
)

from ._request import failure_stage, share_identity, storage_stage
from .diagnostics import Stage
from .errors import StorageError
from .events import (
    ClientEffectEvent,
    ProgressUpdateEvent,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
    WorkflowTaskAdded,
    WorkflowTaskUpdated,
)
from .models import (
    Annotation,
    DurationSummary,
    FileSource,
    Task,
    ThreadMetadata,
    URLSource,
    Workflow,
    WorkflowItem,
    WorkflowSummary,
)
from .store import StoreItemType, ThreadStore
from .widget_stream import stream_widget
from .widgets import Markdown, Text, WidgetRootInput

_CLIENT_TOOL_CONFLICT = "Only one client tool may be requested per turn."


def isolate_input_guardrail[TContext](
    check: InputGuardrail[TContext],
) -> InputGuardrail[TContext]:
    """Give a check a private copy of structured messages, leaving context shared.

    Server applies this to the starting agent and run configuration. Apply it
    when constructing an agent tool with a custom structured input builder.
    """
    callback = check.guardrail_function

    @wraps(callback)
    def inspect(context, agent, data):
        return callback(
            context, agent, deepcopy(data) if isinstance(data, list) else data
        )

    # wraps cannot copy a name from a callable instance or partial. Keep the
    # SDK's inferred policy name without writing it into the checkpoint.
    if not check.name:
        inspect.__name__ = check.get_name()
    return replace(check, guardrail_function=inspect)


@dataclass(frozen=True, slots=True)
class _ClientToolRequest:
    call_id: str
    name: str
    arguments: dict[str, Any]
    continuation: Literal["local", "responses"]


class AgentContext[TContext](BaseModel):
    """State and app events for a single response run.

    Turnspan supplies this context to agent tools and providers on each run.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    thread: ThreadMetadata
    store: Annotated[ThreadStore[TContext], SkipValidation]
    request_context: TContext
    resume_from: WorkflowItem | None = Field(exclude=True, repr=False)
    _turn_id: str | None = None
    _effect_failure: StorageError | None = None
    _workflow_item: WorkflowItem | None = None
    _resumed_workflow_id: str | None = None
    _client_tool_request: _ClientToolRequest | None = None
    _client_tool_conflict: bool = False
    _client_tool_continuation: Literal["local", "responses"] = "local"
    _client_tools_allowed: bool = True
    _events: asyncio.Queue[ThreadStreamEvent] = PrivateAttr(
        default_factory=asyncio.Queue
    )

    def model_post_init(self, _context: Any, /) -> None:
        if self.resume_from is None:
            return
        if self.resume_from.thread_id != self.thread.id:
            raise ValueError("The saved workflow must belong to the current thread.")
        self._workflow_item = self.resume_from.model_copy(deep=True)
        self._resumed_workflow_id = self._workflow_item.id

    @property
    def workflow_item(self) -> WorkflowItem | None:
        """The active workflow for this run."""
        return self._workflow_item

    @workflow_item.setter
    def workflow_item(self, item: WorkflowItem | None) -> None:
        self._workflow_item = item

    def generate_id(
        self, type: StoreItemType, thread: ThreadMetadata | None = None
    ) -> str:
        """Generate a new store-backed id for the given item type."""
        with storage_stage(Stage.GENERATE_ID):
            if type == "thread":
                return self.store.generate_thread_id(self.request_context)
            return self.store.generate_item_id(
                type, thread or self.thread, self.request_context
            )

    async def run_effect[T](self, key: str, apply: Callable[[str], Awaitable[T]]) -> T:
        """Reserve a logical action once and pass its ID to a cooperating destination.

        Choose a stable application key for this action within the thread. Return
        from apply only on confirmed success. A timeout, cancellation or exception
        leaves an unknown receipt for reconciliation. No automatic replay.
        """
        if self._turn_id is None:
            raise RuntimeError("An external action needs a running server turn.")
        if self._effect_failure is not None:
            raise self._effect_failure
        scope = (self.thread.id, self._turn_id)
        try:
            with storage_stage(Stage.RESERVE_EFFECT):
                receipt = await self.store.reserve_effect(
                    *scope, key, self.request_context
                )
            with failure_stage(Stage.AGENT_TOOL):
                result = await apply(receipt.effect_id)
            with storage_stage(Stage.RESOLVE_EFFECT):
                await self.store.resolve_effect(
                    *scope, receipt.effect_id, self.request_context, applied=True
                )
            return result
        except (Exception, asyncio.CancelledError) as error:
            # A tool formatter may translate exceptions into a normal result.
            # Retain only a safe marker and the original diagnostic identity.
            if self._effect_failure is None:
                self._effect_failure = StorageError(
                    "Verify the action before retrying."
                )
                share_identity(error, self._effect_failure)
            # A deadline can convert cancellation into a tool result outside
            # this frame. Keep the marker, but preserve caller cancellation.
            if isinstance(error, asyncio.CancelledError):
                raise
            raise self._effect_failure from None

    def request_client_tool(
        self,
        tool: ToolContext[AgentContext[TContext]],
        *,
        name: str,
        arguments: dict[str, Any],
    ) -> None:
        """Request a browser callback for this invocation of an Agents SDK tool.

        Configure the agent to stop at the calling tool. The browser receives one
        pending call when the run finishes and supplies its result on the next turn.
        The server owns the continuation policy for the run.
        """
        if tool.context is not self or not tool.tool_call_id:
            raise ValueError("Pass the ToolContext for the current tool invocation.")
        if not self._client_tools_allowed:
            raise ValueError(
                "Reviewed text delivery cannot issue a browser tool request."
            )
        if self._client_tool_request is not None:
            self._client_tool_conflict = True
            raise ValueError(_CLIENT_TOOL_CONFLICT)

        self._client_tool_request = _ClientToolRequest(
            call_id=tool.tool_call_id,
            name=name,
            arguments=arguments,
            continuation=self._client_tool_continuation,
        )

    async def stream_widget(
        self,
        widget: WidgetRootInput | AsyncGenerator[WidgetRootInput],
        copy_text: str | None = None,
    ) -> None:
        """Stream a widget into the thread by enqueueing widget events."""
        async with aclosing(
            stream_widget(self.thread, widget, copy_text, self.generate_id)
        ) as events:
            async for event in events:
                if isinstance(event, (ThreadItemAddedEvent, ThreadItemDoneEvent)):
                    await self.end_workflow()
                await self._queue_event(event)

    async def end_workflow(
        self, summary: WorkflowSummary | None = None, expanded: bool = False
    ) -> None:
        """Finalize the active workflow item, optionally attaching a summary."""
        if self.workflow_item is not None:
            event = self._finish_workflow(
                self.workflow_item, summary=summary, expanded=expanded
            )
            if event is not None:
                await self._queue_event(event)

    def _workflow_has_content(self, item: WorkflowItem) -> bool:
        return (
            item.id == self._resumed_workflow_id
            or item.workflow.type == "reasoning"
            or bool(item.workflow.tasks)
            or item.workflow.summary is not None
        )

    def _finish_workflow(
        self,
        item: WorkflowItem,
        *,
        summary: WorkflowSummary | None = None,
        expanded: bool = False,
    ) -> ThreadItemDoneEvent | ThreadItemReplacedEvent | None:
        if self.workflow_item is not None and self.workflow_item.id == item.id:
            self.workflow_item = None

        if summary is None and not self._workflow_has_content(item):
            return None
        if summary is not None:
            item.workflow.summary = summary
        elif item.workflow.summary is None:
            delta = datetime.now(item.created_at.tzinfo) - item.created_at
            item.workflow.summary = DurationSummary(duration=int(delta.total_seconds()))
        item.workflow.expanded = expanded
        if item.id == self._resumed_workflow_id:
            return ThreadItemReplacedEvent(item=item)
        return ThreadItemDoneEvent(item=item)

    async def start_workflow(self, workflow: Workflow) -> None:
        """Finish the previous workflow and start a new one."""
        await self.end_workflow()
        item = self._open_workflow(workflow)

        if workflow.type != "reasoning" and not workflow.tasks:
            # Defer sending added event until we have tasks
            return

        await self._queue_event(ThreadItemAddedEvent(item=item))

    def _open_workflow(self, workflow: Workflow) -> WorkflowItem:
        item = WorkflowItem(
            id=self.generate_id("workflow"),
            created_at=datetime.now(UTC),
            workflow=workflow.model_copy(deep=True),
            thread_id=self.thread.id,
        )
        self.workflow_item = item
        return item

    async def update_workflow_task(self, task: Task, task_index: int) -> None:
        """Update an existing workflow task and stream the delta."""
        if self.workflow_item is None:
            raise ValueError("Workflow is not set")
        # ensure reference is updated in case task is a copy
        self.workflow_item.workflow.tasks[task_index] = task.model_copy(deep=True)
        await self._queue_event(
            ThreadItemUpdatedEvent(
                item_id=self.workflow_item.id,
                update=WorkflowTaskUpdated(
                    task=task,
                    task_index=task_index,
                ),
            )
        )

    async def add_workflow_task(self, task: Task) -> None:
        """Append a workflow task and stream the appropriate event."""
        item = self.workflow_item or self._open_workflow(
            Workflow(type="custom", tasks=[])
        )
        workflow = item.workflow
        workflow.tasks.append(task.model_copy(deep=True))

        if (
            item.id != self._resumed_workflow_id
            and workflow.type != "reasoning"
            and len(workflow.tasks) == 1
        ):
            await self._queue_event(ThreadItemAddedEvent(item=item))
        else:
            await self._queue_event(
                ThreadItemUpdatedEvent(
                    item_id=item.id,
                    update=WorkflowTaskAdded(
                        task=task,
                        task_index=len(workflow.tasks) - 1,
                    ),
                )
            )

    async def _queue_event(self, event: ThreadStreamEvent) -> None:
        # A tool can publish several changes before the browser reads the first.
        await self._events.put(event.model_copy(deep=True))

    async def emit(self, event: ProgressUpdateEvent | ClientEffectEvent) -> None:
        """Send transient progress or a browser effect during streaming delivery.

        Reviewed text delivery discards these events. Use `stream_widget`
        or the workflow methods to publish durable UI items.
        """
        if not isinstance(event, (ProgressUpdateEvent, ClientEffectEvent)):
            raise TypeError(
                "Agent tools can emit only progress updates and client effects."
            )
        await self._queue_event(event)


class ResponseStreamConverter:
    """Convert streamed Agents SDK output into ChatKit thread items and events.

    Defines overridable methods for adapting streamed data (such as image
    generation results and partial updates) into the forms expected by ChatKit.
    """

    partial_images: int | None = None
    """
    The expected number of partial image updates for an image generation result.

    When set, this value is used to normalize partial image indices into a
    progress value in the range [0, 1]. If unset, all partial image updates are
    assigned a progress value of 0.
    """

    def __init__(self, *, partial_images: int | None = None):
        """
        Args:
            partial_images: The expected number of partial image updates for image
                generation results, or None if no progress normalization should
                be performed.
        """
        self.partial_images = partial_images

    async def base64_image_to_url(
        self,
        image_id: str,
        base64_image: str,
        partial_image_index: int | None = None,
    ) -> str:
        """
        Convert a base64-encoded image into a URL.

        This method is used to produce the URL stored on thread items for image
        generation results.

        Args:
            image_id: The Turnspan image item ID, shared by its previews and final image.
            base64_image: The base64-encoded image.
            partial_image_index: The index of the partial image update, starting from 0.

        Returns:
            A URL string.
        """
        return f"data:image/png;base64,{base64_image}"

    def partial_image_index_to_progress(self, partial_image_index: int) -> float:
        """
        Convert a partial image index into a normalized progress value.

        Args:
            partial_image_index: The index of the partial image update, starting from 0.

        Returns:
            A float between 0 and 1 representing progress for the image
            generation result.
        """
        if self.partial_images is None or self.partial_images <= 0:
            return 0.0

        return min(1.0, partial_image_index / self.partial_images)

    async def file_citation_to_annotation(
        self, file_citation: AnnotationFileCitation
    ) -> Annotation | None:
        """Convert a Responses API file citation into an assistant message annotation."""
        filename = file_citation.filename
        if not filename:
            return None

        return Annotation(
            source=FileSource(filename=filename, title=filename),
            index=file_citation.index,
        )

    async def container_file_citation_to_annotation(
        self, container_file_citation: AnnotationContainerFileCitation
    ) -> Annotation | None:
        """Convert a Responses API container file citation into an assistant message annotation."""
        filename = container_file_citation.filename
        if not filename:
            return None

        return Annotation(
            source=FileSource(filename=filename, title=filename),
            index=container_file_citation.end_index,
        )

    async def url_citation_to_annotation(
        self, url_citation: AnnotationURLCitation
    ) -> Annotation | None:
        """Convert a Responses API URL citation into an assistant message annotation."""
        return Annotation(
            source=URLSource(url=url_citation.url, title=url_citation.title),
            index=url_citation.end_index,
        )


async def accumulate_text[TWidget: Markdown | Text](
    events: AsyncIterator[StreamEvent],
    base_widget: TWidget,
) -> AsyncIterator[TWidget]:
    text = ""
    yield base_widget
    async for event in events:
        if event.type == "raw_response_event":
            if event.data.type == "response.output_text.delta":
                text += event.data.delta
                yield base_widget.model_copy(update={"value": text})
    yield base_widget.model_copy(update={"value": text, "streaming": False})
