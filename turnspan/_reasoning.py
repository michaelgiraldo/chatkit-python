"""Project provider reasoning summaries onto ChatKit workflow tasks."""

from openai.types.responses import (
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseReasoningSummaryTextDoneEvent,
)

from .events import ThreadItemUpdatedEvent, WorkflowTaskAdded, WorkflowTaskUpdated
from .models import ThoughtTask, WorkflowItem


class _ReasoningProgress:
    """Stream only the first task. Append later summaries when complete."""

    def __init__(self) -> None:
        self._source: tuple[str, int] | None = None
        self._first: ThoughtTask | None = None

    def handle(
        self,
        event: ResponseReasoningSummaryTextDeltaEvent
        | ResponseReasoningSummaryTextDoneEvent,
        item: WorkflowItem | None,
    ) -> ThreadItemUpdatedEvent | None:
        if item is None:
            return None

        tasks = item.workflow.tasks
        source = (event.item_id, event.summary_index)
        # A tool may have replaced the first task with an equal-valued one.
        # Only update the original slot while we still own it.
        first = self._first
        if first is not None and self._source == source and tasks and tasks[0] is first:
            if event.type == "response.reasoning_summary_text.delta":
                first.content += event.delta
            else:
                first.content = event.text
                self._first = None
            update = WorkflowTaskUpdated(task=first.model_copy(), task_index=0)
        else:
            if event.type == "response.reasoning_summary_text.delta":
                if item.workflow.type != "reasoning" or tasks:
                    return None
                self._source = source
                task = self._first = ThoughtTask(content=event.delta)
            else:
                task = ThoughtTask(content=event.text)
            tasks.append(task)
            update = WorkflowTaskAdded(
                task=task.model_copy(), task_index=len(tasks) - 1
            )

        return ThreadItemUpdatedEvent(item_id=item.id, update=update)
