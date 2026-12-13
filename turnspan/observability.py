"""Adapters for application-owned logging and tracing."""

import json
import logging

from .diagnostics import Diagnostic, RequestOutcome


class TurnspanJSONFormatter(logging.Formatter):
    """Serialize Turnspan events without log messages, arguments or tracebacks.

    Attach to a handler for the `turnspan` logger. Unrelated records produce
    an empty JSON object, including records from other libraries.
    """

    def format(self, record: logging.LogRecord) -> str:
        event: object = vars(record).get("turnspan_event")
        if type(event) is Diagnostic or type(event) is RequestOutcome:
            return json.dumps(event.to_dict(), separators=(",", ":"), allow_nan=False)
        return "{}"


def record_span_event(event: Diagnostic | RequestOutcome) -> None:
    """Append a Turnspan event to the application's current recording span.

    Install the `opentelemetry` extra and pass this callback as
    `on_diagnostic`, `on_request_finished`, or both. The application owns
    the span lifetime, sampling, status and export.
    """
    from opentelemetry import trace

    span = trace.get_current_span()
    if span.is_recording():
        span.add_event(
            f"turnspan.{event.event}",
            attributes={
                f"turnspan.{key}": value
                for key, value in event.to_dict().items()
                if key != "event" and value is not None
            },
        )
