# Prepare your app for production

Verify the installed wheel, the authenticated endpoint and the data your
app retains. Use a disposable account and synthetic messages for these checks.

| Check | Evidence to collect |
| --- | --- |
| [Installed build](pin-the-fork.md#verify-what-serves-live-traffic) | The serving revision uses the intended wheel and source commit. |
| [HTTP delivery](../migrations/20-to-21.md) | Stall the final write in a test. Confirm the app can reload a completed reply after failed delivery. |
| [Provider settings](../migrations/23-to-24.md#move-provider-overrides) | Check the resolved settings on the starting agent and exercise dynamic handoff targets. |
| [Store recovery](../migrations/23-to-24.md#rehearse-the-upgrade) | Resume a waiting review, an accepted continuation and a callback after restart. For older databases, [prepare the schema 5 upgrade](../migrations/22-to-23.md#switch-writers-together) first. |
| [Hosted MCP](../migrations/21-to-22.md) | Finish hosted approvals from Turnspan 21 or earlier before switching workers. A Turnspan 22 review can resume with the original agent, destination and approval mode. Test that a changed destination blocks it. |
| [Access control](#security-and-authentication) | The owner can reopen a thread. Another visitor cannot read it or use its attachments. |
| [Streaming](#check-thread-history-with-a-signed-visitor-session) | Stop a reply, reopen the partial result and send a follow-up. |
| [Monitoring](#monitor-logs-and-errors) | A failed request can be traced to its saved outcome without logging content. |
| [Retention](#handle-pii-and-data-retention) | Delayed cleanup removes expired data and leaves active threads intact. |
| [Frontend](#domain-keys) | Each production hostname loads ChatKit and uses the right endpoint. |

## Localize prompts, UI copy, and tool output

ChatKit uses the browser locale by default. Set `locale` on the client to
follow an app language picker. Choose the backend locale from a saved
preference or `Accept-Language`, validate it against supported languages and
supply a fallback. A frontend setting alone cannot translate server messages.

Add the validated locale to your app's request context. Use it for tool
output, progress messages and approved public errors. For example, this
helper reads translations from your app's compiled `messages` catalogs.

```python
import gettext
from dataclasses import dataclass
from pathlib import Path

from turnspan.events import ProgressUpdateEvent


@dataclass(frozen=True)
class RequestContext:
    user_id: str
    locale: str


def loading_document(context: RequestContext) -> ProgressUpdateEvent:
    messages = gettext.translation(
        "messages",
        localedir=Path(__file__).parent / "locales",
        languages=[context.locale],
        fallback=True,
    )
    return ProgressUpdateEvent(
        icon="document", text=messages.gettext("Loading document…")
    )
```

In a streaming tool, call
`await ctx.context.emit(loading_document(ctx.context.request_context))`.
For the model's reply, select instructions from trusted configuration for
that locale. Test the fallback with a language your app does not support.

## Monitor logs and errors

Track HTTP responses, stream errors and durable outcomes separately.
An HTTP 200 response can contain a failed stream. A timeout can follow a
successful write. Use the [troubleshooting guide](troubleshoot.md) to
decide what can safely be repeated.

### Capture client logs

Use the [ChatKit.js events](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/chatkitevents/)
or the React `onError` and `onLog` callbacks to count failures. Keep an
allowlist of the fields your app needs. Client events may contain message
contents, error text and tool arguments. This example records only the event
category.

```js
chatkit.addEventListener("chatkit.error", () => {
  sendToTelemetry({ name: "chatkit.error" });
});
```

### Monitor your ChatKit endpoint

Preserve the server-generated `X-Request-ID` header and the structured
[diagnostic fields](../api/turnspan/diagnostics.md) from the `turnspan`
logger. Match the header to `turnspan_request_id` on Python log records or
`request_id` in [JSON logs](../api/turnspan/observability.md). A synchronous
[application observer](troubleshoot.md#connect-an-application-observer)
can also enqueue these events. Keep exceptions, tracebacks and raw requests
out of telemetry. Audit the app server and provider tracing separately.

Use `execution_id` and `revision` to [follow a goal across requests](execution.md#find-the-right-attempt).
A request that only reads a receipt can lack both fields. Keep `request_id`
for individual requests, including those rejected before an attempt starts.

Count requests with `request.finished`. Group by operation, outcome and
delivery. Count `operation.failed` separately by stage and code. A single
request can report several failures, including an observer failure after
a successful save. Track rejections, cancellations and superseded turns
separately from unexpected failures. Count authentication and policy failures
that happen before dispatch in your app's own endpoint metrics.

For HTTP 422 and streaming messages, use the [public error
contract](../api/turnspan/errors.md#choose-what-visitors-can-see). An encoder
or connection failure can end the response before the browser receives an
error event.

## Security and authentication

Keep service credentials on the server. Treat user text, browser action
payloads, attachment content and tool results as untrusted input. Keep
instructions separate from those values. Check permission to perform each
action before the tool runs, including when [resuming a review](tool-approvals.md).

### Test replacement across workers

Run two server instances against the same store. Delay one model response,
then replace its turn from the second instance. Let the first response
request a local tool. The old tool should never start. Repeat with thread
deletion and a paused approval. Run the [store checks](../api/turnspan/store_checks.md)
to verify that the adapter distinguishes a running owner from a settled one.

Turnspan checks the [running turn](custom-store.md#admit-a-turn-and-commit-its-reply)
before each model or local tool call made through its Agents SDK run hooks,
including handoffs and approved tool calls. It checks the restored turn
before launching a resumed run. A store outage stops dispatch.

This check cannot revoke an operation already dispatched. A provider can
run hosted tools within a model request. A child launched with
`Agent.as_tool()` uses its own run hooks. Application callbacks and
provider retries can also run independently of these checks. Protect
external changes at the destination. Verify authority as close as possible
to the write, deduplicate repeated operations and check the outcome of an
interrupted request before retrying it. Use [`AgentContext.run_effect`](execution.md#track-external-writes)
to track an action through a worker restart. Test recovery against a
destination that accepts the supplied idempotency key.

### Authenticate your ChatKit endpoint

[Authenticate each request](http-delivery.md#authenticate-your-chatkit-endpoint)
and scope every store and tool call to the resulting owner. Test a missing
session and an authenticated second visitor who tries to open the first
visitor's thread.

### Apply app request policy before processing

If you enforce body limits or restrict commands, [inspect the request before
dispatch](http-delivery.md#apply-app-request-policy-before-processing).
Apply [file checks](upload-files.md) to upload endpoints too.

### Own custom HTTP delivery

If your app replaces the FastAPI adapter, [verify response framing and
disconnect cleanup](http-delivery.md#own-custom-http-delivery). Test errors
before headers, failures mid-stream and a client that stops reading.

## Check thread history with a signed visitor session

Run the [local signed smoke example](../examples/installed_app_smoke.py) from
the Turnspan checkout before testing your deployed endpoint.

```sh
uv run --locked --isolated --no-dev --group demo --extra fastapi --extra sqlite \
  python -m docs.examples.installed_app_smoke
```

It runs a FastAPI route and SQLite store under Uvicorn on a loopback port,
with temporary signed test identities. The client closes an HTTP stream
mid-reply. The smoke test reloads the partial reply, verifies owner isolation,
and sends a follow-up message. It also exercises a cancelled widget action and
a subsequent action that completes.

Use the same checks with your application's store factory and session flow.

After deploying, list threads through the same HTTPS endpoint the browser uses.
A health check or successful sign-in can pass while the app's chat server or
store still fails to initialize. Turnspan handles `threads.list` by calling
`store.load_threads` with the authenticated request context. This reads history
without creating a thread or running the agent.

Use your app's normal session flow to obtain a short-lived credential for a
fresh test visitor whose history is empty. Session issuance and the credential
format belong to your app. For a bearer-token deployment, supply the session
token in `CHATKIT_SESSION_TOKEN` and the deployed ChatKit URL in `CHATKIT_URL`.
For cookie-based authentication, send the visitor's session cookie instead.

```bash
set -o pipefail
curl --silent --show-error --fail --max-time 15 \
  --header 'Content-Type: application/json' --header @- \
  --data '{"type":"threads.list","params":{}}' "${CHATKIT_URL:?}" <<EOF | \
  jq --exit-status '.data == [] and .has_more == false and .after == null'
Authorization: Bearer ${CHATKIT_SESSION_TOKEN:?}
EOF
```

Expect HTTP 200 and an empty JSON page, typically
`{"data":[],"has_more":false}`. The command prints only whether the page matches.
If the route denies the request, check the session and the URL. If it returns
HTTP 500, check the app's server construction, store configuration and database
read permissions. Repeat without the credential and confirm the protected route
rejects the request according to your app's authentication policy.

## Handle PII and data retention

Set retention rules for personally identifiable information (PII) in both
the visible transcript and private model history.

- Private model exchanges can contain tool arguments, results, and attachment
  content that never appeared in the browser. Include exchanges, pending
  continuations, transcript items, attachments, and any provider-stored
  responses in your policy.
- **Distinguish item removal from thread deletion.** Removing a transcript item
  leaves its saved model exchange available on later turns, even after a
  restart.
- **Avoid storing unnecessary PII** in thread metadata or tool return values.
- **Encrypt data at rest** using your database’s built‑in features or
  application‑level encryption where needed.

Deleting a thread from the packaged SQLite store removes its transcript,
model exchanges and saved continuations. Attachment records, file contents
and provider responses require separate cleanup. Record any IDs needed for
that work in a durable job before deleting the thread.

A turn can create several provider responses.
In Responses memory mode, each completed exchange records only the last
response ID. Track each response your app needs to delete when it is created.
Use the [attachment deletion flow](upload-files.md#enforce-attachment-access-control)
to remove bound attachment records and file bytes. Apply your retention policy
separately to backups and traces.

### Test delayed and repeated cleanup

Your application decides when a thread expires. If cleanup runs asynchronously,
test it with synthetic messages, a clock you can advance, and an expiration
event you can hold and deliver twice. If you also store messages with a
provider, record which provider-side resources your policy covers and how you remove them.

| Scenario | What to verify |
| --- | --- |
| A thread expires with no further activity. | Deliver the event twice. The expired data is gone from each store your policy covers, the second delivery succeeds, and an unrelated thread still reloads. |
| A visitor resumes before cleanup runs. | If your policy allows renewal, save a new reply, deliver the old event twice, and reload the thread through the chat endpoint. The new reply and all history still covered by your policy remain readable. |
| Your app restores a thread after expiration. | If an old event can still delete the original provider conversation, allocate a fresh one. Save a reply there, deliver the old event twice, and verify that only the retired conversation was deleted and the restored reply reloads. If expiration is final, verify that reopening is rejected and a newly created chat survives. |
| Older and newer messages coexist. | Advance the clock past the older message’s original deadline while the thread is active. Reload and check exactly which messages appear. A policy measured from the thread’s last activity should preserve both messages and any references needed to read them. |

## Domain keys

ChatKit uses a [domain key](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/customapiconfig/#domainkey) to verify your registered frontend domain. Your backend still authenticates each request.

1. Open the [domain allowlist](https://platform.openai.com/settings/organization/security/domain-allowlist) for your OpenAI organization.
2. Register each hostname that will host your ChatKit UI (for example,
`app.example.com`, `support.example.com`).
3. Copy the generated **domain key** for each entry.

Set `domainKey` alongside the URL of your Turnspan endpoint.

```ts
const options = {
  api: {
    url: "https://app.example.com/chatkit",
    // Copy this value from the domain allowlist entry.
    domainKey: "your-domain-key",
  },
};
```

Test the deployed frontend on each registered hostname.
