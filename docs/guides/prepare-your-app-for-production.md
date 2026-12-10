# Prepare your app for production

This guide covers the operational work you should do before rolling out a ChatKit‑powered experience in production:

- Set up **localization** so prompts, system messages, and tool output match the user’s locale.
- Configure **monitoring and logging** so you can debug issues and correlate ChatKit traffic with your backend traces.
- Review **security and authentication** for your ChatKit endpoint.
- Register and use **domain keys** to lock ChatKit down to your approved hostnames.

Use it as a checklist alongside your own product’s launch process.

## Localize prompts, UI copy, and tool output

By the time you go live, you should have a clear story for which locales you support and how locale flows from the client into your backend and model prompts.

ChatKit always picks a **single active locale** and:

- Uses the **browser locale by default**.
- Lets you **override the locale on the client** (for example, from your own locale picker) by passing the `locale` option when you initialize ChatKit.

Resolve the locale for your backend from the user's preferences or the
request's `Accept-Language` header. Validate it against the locales your app
supports and apply a fallback.

At a minimum:

- **Decide which locales you support** (for example `["en", "fr", "de"]`) and what the default/fallback is.
- **Localize tool output and error messages** so the assistant’s replies feel consistent with the rest of your product.

For example, you might include locale in your per‑request context:

```python
from dataclasses import dataclass


@dataclass
class RequestContext:
    user_id: str
    locale: str
```

Then, when you build prompts or tool output, read `context.locale` and render language‑appropriate text using your localization system. For example, with `gettext`:

```python
from pathlib import Path
import gettext

from agents import RunContextWrapper, function_tool
from turnspan.agents import AgentContext
from turnspan.events import ProgressUpdateEvent


LOCALE_DIR = Path(__file__).parent / "locales"
_translations: dict[str, gettext.NullTranslations] = {}


def get_translations(locale: str) -> gettext.NullTranslations:
    """Return a gettext translation object for the given locale."""
    if locale not in _translations:
        _translations[locale] = gettext.translation(
            "messages",  # your .po/.mo domain
            localedir=LOCALE_DIR,
            languages=[locale],
            fallback=True,
        )
    return _translations[locale]


@function_tool()
async def load_document(
    ctx: RunContextWrapper[AgentContext],
    document_id: str,
):
    locale = ctx.context.request_context.locale
    _ = get_translations(locale).gettext
    await ctx.context.emit(
        ProgressUpdateEvent(icon="document", text=_("Loading document…"))
    )
    doc = await get_document_by_id(document_id)
    if not doc:
        raise ValueError(_("We couldn’t find that document."))
    return doc
```

When you call the model (for example via the OpenAI Responses API), include the user’s locale either directly in the prompt or as part of a system message so the model responds in the right language.

## Monitor logs and errors

You should be able to answer questions like “what went wrong for this user at this time?” and “are ChatKit requests healthy right now?” before you roll out broadly.

### Capture client logs

On the **client side**, subscribe to ChatKit’s log and error events and forward them into your own telemetry system, tagged with:

- User identifier (or stable anonymous id).
- Session or request id.
- The current thread id.

In React, use the `onLog` and `onError` callbacks for
[ChatKit.js events](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/chatkitevents/).

```tsx
import { ChatKit, useChatKit } from "@openai/chatkit-react";

export function SupportChat({
  backendUrl,
  domainKey,
  userId,
}: {
  backendUrl: string;
  domainKey: string;
  userId: string;
}) {
  const { control } = useChatKit({
    api: { url: backendUrl, domainKey },
    onLog: ({ name, data }) =>
      sendToTelemetry({
        name,
        // Avoid forwarding raw message text or tool arguments directly.
        data: scrubSensitiveFields(data),
        userId,
      }),
    onError: ({ error }) =>
      sendToTelemetry({
        name: "chatkit.error",
        error: scrubSensitiveFields(error),
        userId,
      }),
  });

  return <ChatKit control={control} className="h-[600px]" />;
}
```

With the web component, listen for `chatkit.log` and `chatkit.error` events:

```ts
import type { OpenAIChatKit } from "@openai/chatkit";

const chatkit = document.getElementById("my-chat") as OpenAIChatKit;

chatkit.addEventListener("chatkit.log", ({ detail }) => {
  sendToTelemetry({
    name: detail.name,
    data: scrubSensitiveFields(detail.data),
    userId,
  });
});

chatkit.addEventListener("chatkit.error", (event) => {
  sendToTelemetry({
    name: "chatkit.error",
    error: scrubSensitiveFields(event.detail.error),
    userId,
  });
});
```

These events can include **PII and message contents**, so avoid blanket-forwarding entire payloads; instead, extract and forward only the fields you need (for example, error codes, item ids, thread ids, and high‑level event names) and/or scrub sensitive fields before sending them to your logging provider.

### Monitor your ChatKit endpoint

Turnspan writes failure diagnostics to Python’s `turnspan` logger. The
message names the failed operation and exception class. A structured log
handler can also read these fields from the `LogRecord`.

| Field | What it tells you |
| --- | --- |
| `turnspan_operation` | Where to investigate, for example `claim_approval`, `commit_model_reply`, `encode_sse` or `finish_turn`. |
| `turnspan_error_type` | The exception class, such as `OperationalError`. |
| `turnspan_turn_id` | The affected turn when available. Failures during request admission can precede creation of a turn. |

Include your app’s request ID in endpoint telemetry so you can correlate a
failure that has no turn ID. Preserve these fields in your logging formatter.
Turnspan’s failure records omit exception messages and tracebacks because a
provider or store may include conversation contents in either. Configure your
application server, SDK tracing and custom handlers separately.

Use the reported operation to decide what to do next.

- **`commit_model_reply`** means the store could not confirm the final
  reply and model exchange. Check the stored turn and its last committed
  exchange before retrying.
- **`finish_turn`** means the final state could not be confirmed. After
  restoring store access, reload the turn and check any external tool’s
  receipt before deciding whether to run it again.
- **`on_turn_finished`** means an application observer failed after the
  store settled the turn. Recover the observer’s work using the saved outcome.
- **`settle_cancelled_sqlite_work`** means a SQLite operation encountered a
  problem while its caller was cancelling. Read the persisted state before
  repeating the request.
- **`encode_sse`** identifies a failure while framing an event for the
  browser. Look at the event producer and reload the thread to see which
  operations committed before delivery failed.

The FastAPI adapter sends the message from `InvalidOperationError` or
`UnsupportedOperationError` to the caller in HTTP 422 responses.
`CustomStreamError` also carries a browser-facing message in streaming
delivery. Put only user-facing text in those exceptions. Once an SSE response
has started, an encoder or connection failure can end it before an error
frame reaches the browser.

Expected missing resources and conflicts have HTTP status codes for endpoint
metrics. A visitor pressing Stop is an ordinary cancellation. Use the durable
turn outcome to distinguish a cancellation from a model or store failure.

## Security and authentication

Production deployments should treat your ChatKit endpoint as a privileged backend:

- **Authenticate every request** to your `/chatkit` endpoint (for example, with your existing session cookies, bearer tokens, or signed JWTs).
- **Authorize access to threads and attachments** based on your own user and tenant model.
- **Protect secrets** such as OpenAI API keys and internal service credentials in environment variables or a secret manager—never in source control.
- **Validate inputs** before calling tools or downstream systems.

You should also be explicit about how you handle **prompt injection**:

- Treat all user text, attachments, and tool output as untrusted input.
- Avoid building any `role="system"` model inputs from values that might come from the user (including fields like subject lines, titles, or descriptions).
- Keep system messages static or derived only from trusted configuration so users cannot silently change your instructions to the model.

### Authenticate your ChatKit endpoint

The Python SDK expects your own app to handle authentication; `Server` works with whatever `RequestContext` you choose. A common pattern is to:

1. Authenticate the incoming HTTP request using your web framework (session middleware, OAuth bearer tokens, etc.).
2. Build a `RequestContext` that includes the authenticated user id, org/tenant, and any roles or scopes.
3. Pass that context into `process_request`.

This example assumes FastAPI authentication middleware that supplies
`request.user` with the application's user identity.

```python
from fastapi import Depends, FastAPI, HTTPException, Request, Response

from turnspan import Server
from turnspan.fastapi import process_request


def get_current_user(request: Request) -> str:
    if not request.user.is_authenticated:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return request.user.identity


app = FastAPI()
store = MyThreadStore(...)
server = Server(agent, store=store)


@app.post("/chatkit")
async def chatkit_endpoint(
    request: Request,
    user_id: str = Depends(get_current_user),
) -> Response:
    context = RequestContext(user_id=user_id, locale=resolve_locale(request))
    return await process_request(server, request, context)
```

Implement `resolve_locale` using the preferences and fallback described above.
Enforce per-user or per-tenant access in your thread store, attachment stores,
and tools. Check the authenticated request context before returning or changing data.

### Apply app request policy before processing

If your app bounds request bodies or applies admission rules, read the body
using your app's policy, then call `parse_request` and inspect the typed
operation. Use `invalid_request_response` to render a parse error and
`process_operation` to run an accepted operation with the authenticated
context. The signed smoke example below exercises this path.

This version replaces the endpoint above. Supply `read_chatkit_body` to enforce
your app's body limit and `authorize_operation` to apply its policy to the
parsed operation.

```python
from fastapi import Depends, Request, Response

from turnspan.errors import InvalidRequestError
from turnspan.fastapi import invalid_request_response, process_operation
from turnspan.protocol import parse_request


@app.post("/chatkit")
async def chatkit_endpoint(
    request: Request,
    user_id: str = Depends(get_current_user),
) -> Response:
    context = RequestContext(user_id=user_id, locale=resolve_locale(request))
    body = await read_chatkit_body(request)
    try:
        operation = parse_request(body)
    except InvalidRequestError as error:
        return invalid_request_response(error)

    await authorize_operation(operation, context)
    return await process_operation(server, operation, context)
```

### Own custom HTTP delivery

The FastAPI processing helpers return Turnspan's SSE response for streaming
operations. If your endpoint needs custom buffering or send deadlines, call
`server.process(parsed_request, context)` with the validated browser request. If you already have a native conversation operation, use `server.execute(operation, context)`.
The endpoint is responsible for mapping operation errors to HTTP responses
and encoding immediate results with `encode_message`.

To observe or buffer typed events while keeping Turnspan's SSE framing and
disconnect cleanup, subclass `ChatKitStreamingResponse`, override
`stream_events(self, result)`, and return your subclass instance from the
route when the server returns a `StreamingResult`. This example calls an
app-supplied `observe_event` function for each event.

```python
from collections.abc import AsyncIterator

from fastapi import Response

from turnspan.events import ThreadStreamEvent
from turnspan.fastapi import ChatKitStreamingResponse
from turnspan.protocol import encode_message
from turnspan.requests import ChatKitReq
from turnspan.server import StreamingResult


class ObservedResponse(ChatKitStreamingResponse):
    async def stream_events(
        self, result: StreamingResult
    ) -> AsyncIterator[ThreadStreamEvent]:
        async for event in result:
            observe_event(event)
            yield event


async def custom_response(
    parsed_request: ChatKitReq, context: RequestContext
) -> Response:
    result = await server.process(parsed_request, context)
    if isinstance(result, StreamingResult):
        try:
            return ObservedResponse(result)
        except BaseException:
            await result.aclose()
            raise
    return Response(content=encode_message(result), media_type="application/json")
```

When the response runs, it closes both the event iterator and the result.
Close the result yourself if the endpoint exits before handing it to the
response. If you implement the HTTP response yourself, consume the stream inside
`async with result` and encode each event with `encode_sse`. Before closing
from another task, cancel and await the active reader. Protect cleanup from
cancellation so pending store writes can finish. After the stream ends or
closes, `result.final_state` reports the state returned by turn persistence.
[Closing a stream](../concepts/thread-stream-events.md#closing-a-stream)

### Check thread history with a signed visitor session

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

### Handle PII and data retention

Because ChatKit threads and items can contain user text, attachments, and tool output:

- **Set retention for both histories.** Private native exchanges can contain tool arguments, results, and attachment content that never appeared in the browser. Include exchanges, pending continuations, transcript items, attachments, and any provider-stored responses in your policy.
- **Distinguish item removal from thread deletion.** Removing a transcript item leaves its saved model exchange available on later turns, even after a restart.
- **Avoid storing unnecessary PII** in thread metadata or tool return values.
- **Encrypt data at rest** using your database’s built‑in features or application‑level encryption where needed.

Deleting a thread from the packaged SQLite store removes its transcript, native
exchanges and saved continuations. If your app also deletes attachments or
provider responses, record the IDs needed for that work in a durable cleanup
job before deleting the thread. A turn can create several provider responses.
In Responses memory mode, each completed exchange records only the last
response ID. Track each response your app needs to delete when it is created.
Use the [attachment deletion flow](accept-rich-user-input.md#enforce-attachment-access-control)
to remove bound attachment records and file bytes. Apply your retention policy
separately to backups and traces.

#### Test delayed and repeated cleanup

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

For a self-hosted backend, ChatKit uses a [domain key](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/customapiconfig/#domainkey) to verify your registered frontend domain. Your backend still authenticates each request.

1. Open the [domain allowlist](https://platform.openai.com/settings/organization/security/domain-allowlist) for your OpenAI organization.
2. Register each hostname that will host your ChatKit UI (for example, `app.example.com`, `support.example.com`).
3. Copy the generated **domain key** for each entry.

Your client configuration should include that `domainKey` alongside the URL to your ChatKit Python backend.

```ts
const options = {
  api: {
    url: "https://your-domain.com/api/chatkit",
    // Copy this value from the domain allowlist entry.
    domainKey: "your-domain-key",
  },
};
```

When you go live, make sure all of your production hostnames are registered in the domain allowlist.
