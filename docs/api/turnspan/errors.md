# Errors

Use `turnspan.errors` for Python exception types. `TurnspanError` is the
common base for domain errors. Application, provider and driver exceptions
can still propagate in Python, including during stream iteration.

## Choose a handler

| Exception | What it means |
| --- | --- |
| `ConfigurationError` | Fix the server or agent settings before running the same request. |
| `InvalidRequestError` | The request failed parsing. Its validation details can contain private input. |
| `InvalidOperationError`, `UnsupportedOperationError` | The operation is invalid or the capability is unavailable. |
| `NotFoundError` | The caller cannot access the resource. |
| `ThreadInactiveError` | A locked or closed thread cannot accept new work. Reload the thread before continuing. |
| `TurnSupersededError` | Another turn took ownership. Stop producing events for the earlier turn. |
| `ConflictError` | Stored state prevents the operation. Catch `TurnSupersededError` first if handling it separately. |
| `ApprovalError` | Required input checks could not be verified, or a review binding or decision is invalid. |
| `StreamError`, `CustomStreamError` | A streaming operation requested a ChatKit error code or a visitor-facing message. |

`RequestError` groups request rejections. `StorageError` groups the storage
contract exceptions. Read `error.reason` for a `FailureCode`. Operational
[diagnostics](diagnostics.md) can identify a more specific reason from
the failing stage. The browser's `ErrorCode` enum describes the ChatKit
protocol separately.

## Choose what visitors can see

Before streaming, the [FastAPI adapter](fastapi.md) sends generic HTTP 422
text for `InvalidOperationError` and `UnsupportedOperationError`. Use
`.public()` on either type to supply trusted visitor-facing copy. Keep private details,
exception text and user inputs out of that copy.

```python
from turnspan.errors import InvalidOperationError


def check_format(mime_type: str) -> None:
    if mime_type != "audio/wav":
        raise InvalidOperationError.public("Choose a WAV file.")
```

A streaming action can raise `CustomStreamError("Choose a different file.")`.
Set `allow_retry=True` only when your app can safely repeat the operation.
A reviewed-text agent suppresses custom exception text from its run to
protect unreviewed output.

Keep visitor-facing errors in application code. For example, reject a
message in `prepare_user_message` or offer a retry from a streaming action.
If a store raises `StreamError` or `CustomStreamError`, Turnspan ignores the
requested message, code and retry flag. FastAPI returns a generic HTTP 500
before streaming. During a stream, the visitor gets a recovery message
with retry disabled. A failed acknowledgment can follow a successful write.

A read-only lookup can explicitly offer a retry after a timeout.

```python
from turnspan.errors import CustomStreamError


async def look_up_status(read_status):
    try:
        return await read_status()
    except TimeoutError:
        raise CustomStreamError(
            "The status lookup timed out. Try again.", allow_retry=True
        ) from None
```

See [troubleshooting](../../guides/troubleshoot.md) for the recovery rules.

::: turnspan.errors
