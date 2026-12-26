# Logging and tracing

Use the `turnspan` logger for readable text or JSON. An application that
already creates OpenTelemetry spans can also attach [request and failure
events](diagnostics.md) to those spans. Choose where to send the records
and how long to retain them in your app.

## Write JSON logs

The plain failure message includes the request reference. After the
attempt starts, use `execution_id` to follow the goal across requests and
`revision` to find the [attempt](../../guides/execution.md#find-the-right-attempt).
For searchable fields, configure a dedicated handler once at application
startup. Set the logger level to `INFO` to include request completions.

```python
import logging

from turnspan.observability import TurnspanJSONFormatter

logger = logging.getLogger("turnspan")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler()
handler.addFilter(lambda record: hasattr(record, "turnspan_event"))
handler.setFormatter(TurnspanJSONFormatter())
logger.addHandler(handler)
```

The formatter serializes the event's `to_dict()` fields. It ignores message
arguments, tracebacks and unrelated extras. The filter above skips records
that would otherwise produce `{}`. Keep a separate text handler if you want
warnings about failed observers. Check your root logger for duplicate output.

## Attach events to an existing span

Add the [`opentelemetry` extra](../../guides/pin-the-fork.md#choose-install-extras)
to the Turnspan pin. Supply your agent and store to this factory.

```python
from turnspan import Server
from turnspan.observability import record_span_event


def build_server(agent, store):
    return Server(
        agent,
        store=store,
        on_diagnostic=record_span_event,
        on_request_finished=record_span_event,
    )
```

Keep a recording span current through stream delivery and cleanup.
`record_span_event` adds `turnspan.operation.failed` and
`turnspan.request.finished` events to that span. Attributes use a
`turnspan.` prefix, including `turnspan.request_id`. Fields with `None`
values are omitted. With no recording span, the callback does nothing.

The app owns span creation, sampling, status and export. Check any separate
instrumentation that automatically records exception details or request
bodies. Keep request, turn and failure IDs in logs and traces. Group metrics
by bounded categories such as operation, stage, code and outcome.

::: turnspan.observability
