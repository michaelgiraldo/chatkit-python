"""Project native SDK events into public ChatKit output and private checkpoints."""

import asyncio
from collections import defaultdict
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import aclosing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from agents import (
    InputGuardrailTripwireTriggered,
    MCPToolCancellationError,
    MessageOutputItem,
    ModelBehaviorError,
    ModelRefusalError,
    ModelTimeoutError,
    OutputGuardrailTripwireTriggered,
    RawResponsesStreamEvent,
    RunResultStreaming,
    StreamEvent,
    ToolCallOutputItem,
    ToolInputGuardrailTripwireTriggered,
    ToolOutputGuardrailTripwireTriggered,
    ToolTimeoutError,
)
from openai.types.responses import ResponseFunctionToolCall
from pydantic import (
    ConfigDict,
    JsonValue,
    TypeAdapter,
    ValidationError,
)

from ._agent_checkpoints import create_approval_checkpoint
from ._agent_output import _CHAT_COMPLETIONS_PLACEHOLDER_ID, _StreamedOutput
from ._approval_inputs import ApprovalInputs
from ._openai_continuation import (
    LocalContinuation,
    ResponsesContinuation,
    encode_continuation,
)
from ._recovery import PublicStreamFailure, ReportedFailure
from ._request import failure_stage
from ._stream import _close_stream
from ._tasks import settle_task
from ._web_search import _WebSearchProgress
from .agents import (
    _CLIENT_TOOL_CONFLICT,
    AgentContext,
    ResponseStreamConverter,
    _ClientToolRequest,
)
from .diagnostics import Stage
from .errors import ConfigurationError, CustomStreamError, ErrorCode, StreamError
from .events import (
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemReplacedEvent,
    ThreadItemUpdatedEvent,
    ThreadStreamEvent,
    WorkflowTaskAdded,
    WorkflowTaskUpdated,
)
from .logger import log_failure
from .models import (
    AssistantMessageContent,
    AssistantMessageItem,
    AssistantMessagePhase,
    ClientToolCallItem,
    ThoughtTask,
    Workflow,
    WorkflowItem,
)
from .turns import (
    ApprovalRequired,
    ClientToolContinuation,
    ClientToolRequest,
    PersistWorkflow,
    _RejectedAgentOutput,
    _RunEvent,
)

_CONTINUATION_ITEMS = TypeAdapter(
    list[dict[str, JsonValue]], config=ConfigDict(hide_input_in_errors=True)
)


def _capture_model_continuation(
    request: _ClientToolRequest, result: RunResultStreaming
) -> ClientToolContinuation:
    if not result.is_complete or not result.raw_responses or result.interruptions:
        raise ValueError("The Agents SDK run did not finish on the browser tool call.")

    calls = [
        item
        for item in result.raw_responses[-1].output
        if isinstance(item, ResponseFunctionToolCall)
    ]
    call_ids = {item.call_id for item in calls}
    if request.call_id not in call_ids or len(call_ids) != len(calls):
        raise ValueError("The browser tool must stop the Agents SDK run at its call.")

    try:
        if request.continuation == "local":
            items = _CONTINUATION_ITEMS.validate_python(
                result.to_input_list(mode="normalized"), strict=True
            )
        else:
            items = _CONTINUATION_ITEMS.validate_python(
                [
                    item.to_input_item()
                    for item in result.new_items
                    if isinstance(item, ToolCallOutputItem) and item.call_id in call_ids
                ],
                strict=True,
            )
    except ValidationError:
        raise ValueError(
            "The Agents SDK did not provide JSON continuation items."
        ) from None

    output_positions: dict[str, list[int]] = defaultdict(list)
    for position, item in enumerate(items):
        if item.get("type") == "function_call" and isinstance(
            call_id := item.get("call_id"), str
        ):
            output_positions[call_id].clear()
        if (
            item.get("type") == "function_call_output"
            and isinstance(call_id := item.get("call_id"), str)
            and call_id in call_ids
        ):
            if not isinstance(item.get("output"), (str, list)):
                raise ValueError("The Agents SDK provided an invalid function output.")
            output_positions[call_id].append(position)
    if any(len(output_positions[call_id]) != 1 for call_id in call_ids):
        raise ValueError(
            "The Agents SDK did not provide one output for each pending function call."
        )

    if request.continuation == "local":
        replayed = [
            position
            for position, item in enumerate(items)
            if item.get("type") == "function_call"
            and item.get("call_id") == request.call_id
        ]
        original = next(item for item in calls if item.call_id == request.call_id)
        if (
            not replayed
            or replayed[-1] >= output_positions[request.call_id][0]
            or any(
                items[replayed[-1]].get(key) != value
                for key, value in {
                    "name": original.name,
                    "arguments": original.arguments,
                    "namespace": original.namespace,
                }.items()
            )
        ):
            raise ValueError(
                "The Agents SDK did not preserve the original browser function call."
            )
        return encode_continuation(LocalContinuation(items=items))

    response_id = result.last_response_id
    if not response_id or response_id == _CHAT_COMPLETIONS_PLACEHOLDER_ID:
        raise ValueError(
            "Responses continuation requires a real OpenAI Responses response ID."
        )
    if len(items) != len(call_ids):
        raise ValueError("Responses continuation may contain only function outputs.")
    return encode_continuation(
        ResponsesContinuation(response_id=response_id, items=items)
    )


_TRIPWIRES = (
    InputGuardrailTripwireTriggered,
    OutputGuardrailTripwireTriggered,
    ToolInputGuardrailTripwireTriggered,
    ToolOutputGuardrailTripwireTriggered,
)


def _sdk_failure_stage(
    error: Exception, stream: RunResultStreaming | None
) -> Stage | None:
    # Use the outer run's operation even if a nested model timed out in a check.
    reported = stream.failure_stage if stream is not None else None
    if reported == "model":
        return Stage.AGENT_MODEL
    if reported == "input_guardrail":
        if isinstance(error, InputGuardrailTripwireTriggered):
            return Stage.AGENT_GUARDRAIL
        return Stage.AGENT_INPUT_GUARDRAIL
    if reported == "output_guardrail":
        if isinstance(error, OutputGuardrailTripwireTriggered):
            return Stage.AGENT_GUARDRAIL
        return Stage.AGENT_OUTPUT_GUARDRAIL

    # The SDK does not label tool failures. Keep their explicit signals.
    if isinstance(
        error,
        (ToolInputGuardrailTripwireTriggered, ToolOutputGuardrailTripwireTriggered),
    ):
        return Stage.AGENT_GUARDRAIL
    if isinstance(error, (ToolTimeoutError, MCPToolCancellationError)):
        return Stage.AGENT_TOOL
    # A stream with no reported stage may have failed in a hook before the
    # first model call. Only infer a model failure outside the event reader.
    if stream is None and isinstance(
        error, (ModelBehaviorError, ModelRefusalError, ModelTimeoutError)
    ):
        return Stage.AGENT_MODEL
    if isinstance(error, _TRIPWIRES):
        # A hook can re-raise a previous rejection. Keep the output private
        # without reporting a new decision by an input or output guardrail.
        return Stage.RUN_AGENT
    return None


@contextmanager
def sdk_call(*, stream: RunResultStreaming | None = None) -> Iterator[None]:
    """Consult failure_stage only for errors reading the SDK's event iterator."""
    try:
        yield
    except StopAsyncIteration:
        raise
    except Exception as error:
        stage = _sdk_failure_stage(error, stream)
        if stage is None:
            raise
        with failure_stage(stage):
            raise


async def _merge_generators[T1, T2](
    agent_events: AsyncIterator[T1],
    context_events: AsyncIterator[T2],
    *,
    on_abort: Callable[[BaseException], bool] | None = None,
    result: RunResultStreaming | None = None,
) -> AsyncGenerator[T1 | T2]:
    async def read(source: AsyncIterator[T1 | T2]) -> T1 | T2:
        if source is context_events:
            return await anext(source)
        with sdk_call(stream=result):
            return await anext(source)

    pending_tasks: dict[asyncio.Task[T1 | T2], AsyncIterator[T1 | T2]] = {
        asyncio.create_task(
            read(agent_events), name="chatkit-agent-event"
        ): agent_events,
        asyncio.create_task(
            read(context_events), name="chatkit-context-event"
        ): context_events,
    }
    drain_agent = False
    try:
        while True:
            done, _ = await asyncio.wait(
                pending_tasks, return_when=asyncio.FIRST_COMPLETED
            )
            exhausted = False
            for task in done:
                try:
                    event = task.result()
                except StopAsyncIteration:
                    exhausted = True
                else:
                    yield event
            if exhausted:
                # Keep events that arrived while we were yielding from the done set.
                for task in pending_tasks.keys() - done:
                    if not task.cancel():
                        try:
                            yield task.result()
                        except asyncio.CancelledError, StopAsyncIteration:
                            pass
                return

            for task in done:
                source = pending_tasks.pop(task)
                pending_tasks[
                    asyncio.create_task(read(source), name=task.get_name())
                ] = source
    except BaseException as error:
        if on_abort is not None:
            drain_agent = on_abort(error)
        raise
    finally:
        # After result.cancel(), the pending SDK read lets the runner finish
        # disposal. Cancelling that read again would interrupt the cleanup.
        for task, source in pending_tasks.items():
            if not task.done() and not (drain_agent and source is agent_events):
                task.cancel()
        settled = asyncio.gather(*pending_tasks, return_exceptions=True)
        if drain_agent:
            try:
                await asyncio.wait((settled,))
            except asyncio.CancelledError:
                await settle_task(settled)
                raise
        else:
            await settled


class _EventWrapper:
    def __init__(self, event: ThreadStreamEvent):
        self.event = event


class _AsyncQueueIterator(AsyncIterator[_EventWrapper]):
    def __init__(self, queue: asyncio.Queue[ThreadStreamEvent]) -> None:
        self._queue = queue

    async def __anext__(self) -> _EventWrapper:
        try:
            return _EventWrapper(await self._queue.get())
        except asyncio.QueueShutDown:
            raise StopAsyncIteration from None


@dataclass(slots=True)
class _StreamingThoughtTracker:
    item_id: str
    index: int
    task: ThoughtTask


_DEFAULT_RESPONSE_STREAM_CONVERTER = ResponseStreamConverter()


def _record_reviewed_phase(
    phases: dict[str, AssistantMessagePhase], event: StreamEvent | _EventWrapper
) -> None:
    if not isinstance(event, RawResponsesStreamEvent):
        return
    data = event.data
    if data.type == "response.created":
        phases.clear()
    elif (
        data.type == "response.output_item.added"
        or data.type == "response.output_item.done"
    ):
        item = data.item
        if (
            item.type == "message"
            and item.phase
            and item.id != _CHAT_COMPLETIONS_PLACEHOLDER_ID
        ):
            phases[item.id] = item.phase


def _reviewed_text_message(
    context: AgentContext,
    result: RunResultStreaming,
    streamed_phases: dict[str, AssistantMessagePhase],
) -> AssistantMessageItem | None:
    text = result.final_output
    if not result.is_complete or not isinstance(text, str):
        raise ConfigurationError(
            "Reviewed text delivery requires a completed string output."
        )
    checks = result.output_guardrail_results
    if not checks or not all(
        check.agent is result.last_agent
        and check.agent_output == text
        and not check.output.tripwire_triggered
        for check in checks
    ):
        raise ConfigurationError(
            "Reviewed text delivery requires a passed output guardrail for the final text."
        )

    if not text:
        return None

    # A tool can produce the final output. Only borrow phase from a matching message.
    phase = None
    if result.new_items and isinstance(result.new_items[-1], MessageOutputItem):
        item = result.new_items[-1].raw_item
        message_phase = item.phase or streamed_phases.get(item.id)
        if (
            message_phase != "commentary"
            and len(item.content) == 1
            and item.content[0].type == "output_text"
            and item.content[0].text == text
        ):
            phase = message_phase
    return AssistantMessageItem(
        id=context.generate_id("message"),
        thread_id=context.thread.id,
        phase=phase,
        created_at=datetime.now(UTC),
        content=[AssistantMessageContent(text=text)],
    )


async def stream_agent_response(
    context: AgentContext,
    result: RunResultStreaming,
    *,
    converter: ResponseStreamConverter = _DEFAULT_RESPONSE_STREAM_CONVERTER,
    delivery: Literal["streaming", "reviewed_text"] = "streaming",
    turn_id: str | None = None,
    approval_inputs: ApprovalInputs | None = None,
    resuming: bool = False,
) -> AsyncGenerator[_RunEvent]:
    """
    Convert a streamed Agents SDK run into ChatKit thread stream events.

    This function consumes a streaming run result and yields `ThreadStreamEvent`
    objects and server-only persistence events as the run progresses.
    Closing the stream early cancels an active run.

    Args:
        context: The AgentContext to use for the stream.
        result: The RunResultStreaming to convert.
        converter: Defines overridable methods for adapting streamed data (such as image
            generation results and partial updates) into the forms expected by ChatKit.
        delivery: Stream events immediately, or publish only the final string after its
            Agents SDK output guardrails pass. Reviewed text excludes intermediate events,
            annotations, app UI events and browser tool handoffs.
        turn_id: The durable turn identifier for cleanup diagnostics.
        approval_inputs: Input policy of the starting agent and its run configuration.
        resuming: A restored SDK state carries the first turn’s guardrail results.

    Returns:
        An async iterator that yields thread stream events representing the run result.
    """
    queue_iterator = _AsyncQueueIterator(context._events)
    cancel_requested = False

    def report_cleanup(
        stage: Stage, error: BaseException, primary: BaseException
    ) -> None:
        # Intentional app messages have no diagnostic to link to.
        parent = (
            None if isinstance(primary, (CustomStreamError, StreamError)) else primary
        )
        log_failure(stage, error, turn_id=turn_id, parent=parent)

    def cancel_run(primary: BaseException) -> bool:
        """Return whether an active runner will settle its pending event read."""
        nonlocal cancel_requested
        if cancel_requested or result.is_complete:
            return False
        cancel_requested = True
        try:
            result.cancel()
        except (Exception, asyncio.CancelledError) as error:
            report_cleanup(Stage.CANCEL_AGENT_RUN, error, primary)
            return False
        return result.run_loop_task is not None and not result.run_loop_task.done()

    cleanup_streams: tuple[AsyncIterator, ...] = ()
    reviewed_phases: dict[str, AssistantMessagePhase] = {}
    produced_items: set[str] = set()
    try:
        with sdk_call():
            model_events = aiter(result.stream_events())
        merged_events = _merge_generators(
            model_events, queue_iterator, on_abort=cancel_run, result=result
        )
        cleanup_streams = (merged_events, model_events)
        if delivery == "reviewed_text":
            # SDK guardrails check the final output, not every event emitted on the way.
            # Consume both sources without exposing or retaining their candidate events.
            async with aclosing(merged_events):
                async for event in merged_events:
                    _record_reviewed_phase(reviewed_phases, event)
            context._events.shutdown(immediate=True)
        elif delivery == "streaming":
            async with aclosing(
                _stream_agent_response(
                    context, merged_events, queue_iterator, converter, produced_items
                )
            ) as events:
                async for event in events:
                    yield event
        else:
            raise ValueError("Unknown Agents response delivery mode.")
        # The merge has drained. If the final close itself fails, propagate it
        # without closing the same producer a second time.
        cleanup_streams = ()
        with failure_stage(Stage.CLOSE_AGENT_STREAM):
            await _close_stream(model_events)
        # The SDK ends its iterator normally if its own run task was cancelled.
        # A cancelled browser read has already exited through the exception path.
        if result.run_loop_task is not None and result.run_loop_task.done():
            try:
                with sdk_call():
                    result.run_loop_task.result()
            except asyncio.CancelledError as error:
                log_failure(Stage.RUN_AGENT, error, turn_id=turn_id)
                raise ReportedFailure(error) from None
        if result.interruptions:
            if context._client_tool_request is not None:
                raise ValueError("A paused run cannot also hand off a browser tool.")
            with failure_stage(Stage.VERIFY_CHECKPOINT):
                inputs = approval_inputs or ApprovalInputs.capture(
                    result.last_agent, None
                )
                if not resuming:
                    inputs.verify_fresh(result)
                checkpoint = create_approval_checkpoint(result, delivery, inputs)
            yield ApprovalRequired(checkpoint)
            return
        if delivery == "reviewed_text":
            if context._client_tool_request is not None:
                raise ValueError(
                    "Reviewed text delivery cannot issue a browser tool request."
                )
            with failure_stage(Stage.VALIDATE_POLICY):
                message = _reviewed_text_message(context, result, reviewed_phases)
            if message is not None:
                yield ThreadItemDoneEvent(item=message)
            return
        if (request := context._client_tool_request) is not None:
            yield ClientToolRequest(
                item=ClientToolCallItem(
                    id=context.generate_id("tool_call"),
                    thread_id=context.thread.id,
                    name=request.name,
                    arguments=request.arguments,
                    created_at=datetime.now(UTC),
                ),
                call_id=request.call_id,
                model_continuation=_capture_model_continuation(request, result),
            )
    except BaseException as error:
        cancel_run(error)
        context._events.shutdown(immediate=True)
        for stream in cleanup_streams:
            try:
                await _close_stream(stream)
            except (Exception, asyncio.CancelledError) as cleanup_error:
                report_cleanup(Stage.CLOSE_AGENT_STREAM, cleanup_error, error)
        if isinstance(error, _TRIPWIRES):
            raise _RejectedAgentOutput(error, produced_items) from error
        if isinstance(error, (CustomStreamError, StreamError)):
            # A guardrail or provider callback can include the unreviewed candidate.
            public = (
                StreamError(ErrorCode.STREAM_ERROR, allow_retry=error.allow_retry)
                if delivery == "reviewed_text"
                else error
            )
            raise PublicStreamFailure(public) from None
        raise


async def _stream_agent_response(
    context: AgentContext,
    events: AsyncIterator[StreamEvent | _EventWrapper],
    queue_iterator: _AsyncQueueIterator,
    converter: ResponseStreamConverter,
    produced_items: set[str],
) -> AsyncGenerator[_RunEvent]:
    output = _StreamedOutput(context, converter, produced_items)
    streaming_thought: _StreamingThoughtTracker | None = None

    def start_reasoning_workflow() -> WorkflowItem:
        workflow_item = context._open_workflow(Workflow(type="reasoning", tasks=[]))
        produced_items.add(workflow_item.id)
        return workflow_item

    search_progress = _WebSearchProgress(start_reasoning_workflow)

    def finish_workflow(item: WorkflowItem):
        search_progress.settle(item)
        return context._finish_workflow(item)

    def relay_context_event(event: ThreadStreamEvent) -> ThreadStreamEvent:
        # The tool owns its live workflow. Queued events describe earlier snapshots.
        if isinstance(event, (ThreadItemAddedEvent, ThreadItemDoneEvent)):
            if event.item.id != context._resumed_workflow_id:
                produced_items.add(event.item.id)
        if isinstance(
            event, (ThreadItemDoneEvent, ThreadItemReplacedEvent)
        ) and isinstance(event.item, WorkflowItem):
            search_progress.settle(event.item)
        return event

    try:
        async for event in events:
            # Events emitted from agent context helpers
            if isinstance(event, _EventWrapper):
                yield relay_context_event(event.event)
                continue

            if event.type != "raw_response_event":
                # Ignore everything else that isn't a raw response event
                continue

            # Handle Responses events
            event = event.data
            search_events = search_progress.handle(event, context.workflow_item)
            if search_events is not None:
                for search_event in search_events:
                    yield search_event
                continue

            if event.type == "response.output_item.added":
                if event.item.type == "reasoning" and not context.workflow_item:
                    yield ThreadItemAddedEvent(item=start_reasoning_workflow())
                elif event.item.type == "message" and context.workflow_item:
                    if completed := finish_workflow(context.workflow_item):
                        yield completed

            if event.type == "response.reasoning_summary_text.delta":
                if not context.workflow_item:
                    continue

                # stream the first thought in a new workflow so that we can show it earlier
                if (
                    context.workflow_item.workflow.type == "reasoning"
                    and len(context.workflow_item.workflow.tasks) == 0
                ):
                    streaming_thought = _StreamingThoughtTracker(
                        item_id=event.item_id,
                        index=event.summary_index,
                        task=ThoughtTask(content=event.delta),
                    )
                    context.workflow_item.workflow.tasks.append(streaming_thought.task)
                    yield ThreadItemUpdatedEvent(
                        item_id=context.workflow_item.id,
                        update=WorkflowTaskAdded(
                            task=streaming_thought.task,
                            task_index=0,
                        ),
                    )
                elif (
                    streaming_thought
                    and streaming_thought.task in context.workflow_item.workflow.tasks
                    and event.item_id == streaming_thought.item_id
                    and event.summary_index == streaming_thought.index
                ):
                    streaming_thought.task.content += event.delta
                    yield ThreadItemUpdatedEvent(
                        item_id=context.workflow_item.id,
                        update=WorkflowTaskUpdated(
                            task=streaming_thought.task,
                            task_index=context.workflow_item.workflow.tasks.index(
                                streaming_thought.task
                            ),
                        ),
                    )
            elif event.type == "response.reasoning_summary_text.done":
                if context.workflow_item:
                    if (
                        streaming_thought
                        and streaming_thought.task
                        in context.workflow_item.workflow.tasks
                        and event.item_id == streaming_thought.item_id
                        and event.summary_index == streaming_thought.index
                    ):
                        task = streaming_thought.task
                        task.content = event.text
                        streaming_thought = None
                        update = WorkflowTaskUpdated(
                            task=task,
                            task_index=context.workflow_item.workflow.tasks.index(task),
                        )
                    else:
                        task = ThoughtTask(content=event.text)
                        context.workflow_item.workflow.tasks.append(task)
                        update = WorkflowTaskAdded(
                            task=task,
                            task_index=len(context.workflow_item.workflow.tasks) - 1,
                        )
                    yield ThreadItemUpdatedEvent(
                        item_id=context.workflow_item.id,
                        update=update,
                    )
            elif (update_event := await output.handle(event)) is not None:
                yield update_event

    except BaseException:
        if context.workflow_item and search_progress.has_tasks(context.workflow_item):
            context.workflow_item = None
        raise

    if context._client_tool_conflict:
        # The Agents SDK can convert a tool exception into a tool result. Never
        # hand off an ambiguous request even if the run handled the exception.
        raise ValueError(_CLIENT_TOOL_CONFLICT)

    context._events.shutdown()

    # Settle native search state before yielding queued events. A disconnect
    # during the drain must not leave an active search in the agent context.
    finished_search_workflow = None
    if context.workflow_item and search_progress.has_tasks(context.workflow_item):
        finished_search_workflow = finish_workflow(context.workflow_item)

    # Drain remaining events
    async for event in queue_iterator:
        yield relay_context_event(event.event)

    if finished_search_workflow is not None:
        yield finished_search_workflow
    elif (workflow := context.workflow_item) and context._workflow_has_content(
        workflow
    ):
        yield PersistWorkflow(
            item=workflow, replace=workflow.id == context._resumed_workflow_id
        )
