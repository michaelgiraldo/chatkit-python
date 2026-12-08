# Quick start

Run the self-hosted ChatKit demo from a checkout of this fork. It uses sample
replies and widgets and runs without a model API key. To add the SDK to an
application, follow [Install Turnspan in an app](index.md#install-turnspan-in-an-app).

## Run your ChatKit server

Install `uv` and `make`, then run this command from the root of the checkout.

```sh
make demo
```

Open [the demo on port 8000](http://127.0.0.1:8000/). The page loads the
official ChatKit browser client from its CDN and sends requests to
`/chatkit` on the same local server. To use a different port, run
`make demo DEMO_PORT=8001` and open that port in the browser.

You can also install the checkout into a Python 3.14 or 3.15 virtual
environment and start the demo with pip.

```sh
python -m pip install '.[fastapi]' uvicorn
python -m uvicorn docs.examples.quickstart:app --host 127.0.0.1 --port 8000
```

## Try the browser flow

1. Send `hello`. The reply is **Hello, world!**
2. Send `widget`, then click **Save demo state**. The card shows **Widget state saved.**
3. Send `slow`. Wait for the first text to appear, then click **Stop response**
   while the reply is still streaming.
4. Reload the page and reopen the thread from **Conversation history**. The
   saved widget and the partial reply are still there. Send another message to
   verify that the thread accepts a follow-up.

## How the demo works

The [runnable backend](examples/quickstart.py) receives every ChatKit
request at `/chatkit`. Its `ChatKitServer.respond(turn)` yields events for
a `Turn` with the thread, trigger, and request context. The widget button
starts a `WidgetActionTurn`, handled by the same responder. The
[shared app factory](examples/demo_app.py) handles the HTTP route and passes
the parsed request and app context to `chatkit.fastapi.process_operation`. The adapter
closes streams on disconnect and returns JSON errors for invalid requests,
missing resources, and conflicting thread state.
[Server integration guide](guides/respond-to-user-message.md)

## Store chat data

The backend uses an [in-memory ThreadStore](examples/in_memory_thread_store.py)
for threads and their items. Data lasts for the current process. For production,
use a durable store that scopes each operation to the authenticated request
context. Configure [attachment storage](guides/accept-rich-user-input.md#configure-an-upload-strategy)
when your app supports files.

## Verify your backend

With the demo server running, send a test message directly to the backend.

```sh
curl --no-buffer --fail-with-body http://127.0.0.1:8000/chatkit \
  --header 'Content-Type: application/json' \
  --data '{
    "type": "threads.create",
    "params": {
      "input": {
        "content": [{"type": "input_text", "text": "Hi there!"}],
        "attachments": [],
        "inference_options": {}
      }
    }
  }'
```

Look for a `thread.item.done` event with `item.type` set to `assistant_message`
and the text `Hello, world!`. The sample responder runs without an API key.

Run `make browser-install` once to install Playwright's Chromium, then run
`make browser-check` to build a wheel and exercise the official ChatKit
component against that wheel on Python 3.14 and 3.15. The browser needs network
access to load the component.

## Generate model responses

Run the [model-backed example](examples/model_quickstart.py) with the same
browser UI. Set `OPENAI_API_KEY` in your environment before starting the server.
The example defaults to `gpt-6.2-sol`. To use a different model available to your
project, pass its ID to `create_app`.

```sh
uv run --locked --isolated --no-dev --group demo --extra fastapi --extra agents uvicorn docs.examples.model_quickstart:app --host 127.0.0.1 --port 8000
```

Open [the model demo](http://127.0.0.1:8000/) and send a message, then a
follow-up. The app streams model responses and gives the model recent saved
messages in chronological order.

``` {.python}
--8<-- "docs/examples/model_quickstart.py"
```

The `simple_to_agent_input` helper converts the stored items into model input.
The stream helper converts agent events into ChatKit events and closes the run
when the client stops the response. See [Respond to a user message](guides/respond-to-user-message.md)
for persistent model state and tool continuations.
