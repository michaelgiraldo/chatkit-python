# Quick start

Run the local demo to send a message, try an interactive widget, and reopen a
conversation in ChatKit. The demo runs a scripted agent and needs no model
API key. To [install a wheel in an app](guides/pin-the-fork.md), use the
command from the [corresponding GitHub release](https://github.com/michaelgiraldo/chatkit-python/releases).

<!-- release-checkout -->

## Run your ChatKit server

The demo needs Git access to GitHub to install the [pinned Agents SDK](migrations/23-to-24.md#verify-the-sdk-source).

Stop older demos before reusing a database. Turnspan 23 and 24 both use
SQLite schema 5. For older files, [finish local function reviews and back up
the database](migrations/22-to-23.md) before the automatic upgrade on open.
Coming from Turnspan 19? [Switch packages in a fresh environment](migrations/19-to-20.md) first.

The scripted demo opens `chatkit-demo.db` on the first valid
request to `/chatkit`. The model demo opens `chatkit-model.db` at startup.

With `uv` and `make` installed, run this command from the root of the checkout.

```sh
make demo
```

Open [the demo on port 8000](http://127.0.0.1:8000/). The page loads the
ChatKit web component from OpenAI’s CDN and sends requests to
`/chatkit` on the same local server. To use a different port, run
`make demo DEMO_PORT=8001` and open that port in the browser.

The browser needs network access to load the ChatKit script. To embed
the same component in your own frontend, use `@openai/chatkit` for TypeScript
definitions or `@openai/chatkit-react` for React bindings.
[Browser setup](https://openai.github.io/chatkit-js/quickstart/)

You can also install the checkout into a fresh Python 3.14 or 3.15 virtual
environment and start the demo with pip.

```sh
python -m pip install '.[fastapi,sqlite]' uvicorn
python -m uvicorn docs.examples.quickstart:app --host 127.0.0.1 --port 8000
```

## Try the browser flow

1. Send `hello`. The reply is **Hello, world!**
2. Send `widget` twice, waiting for each response to finish. Click **Save demo
   state** on the second card. Only that card changes.

    ![The first card still offers Save demo state. The second says Widget state saved.](assets/widget-action.jpg)

3. Send `slow`. Wait for the first text to appear, then click **Stop response**
   while the reply is still streaming.
4. Reload the page and reopen the thread from **Conversation history**. The
   saved widget and the partial reply are still there. Send another message to
   verify that the thread accepts a follow-up.

## How the demo works

The [example agent](examples/quickstart.py) has two tools. One displays a
widget. Clicking its button invokes a server-side action that yields
`ReplaceWidget`. The other looks up a reference code and returns it to the
agent. To see how model history differs from the visible transcript, send
`remember`. The browser shows **Saved.** Reload the thread and send `recall`.
The reply includes **PINE-42**, the result of the earlier tool call.

The [shared app factory](examples/demo_app.py) parses requests at `/chatkit`
and passes each request and its user context to
`turnspan.fastapi.process_operation`. The adapter handles disconnects and
returns HTTP errors for invalid requests, missing resources, and conflicts.
Inspect the [operation names and response formats](guides/http-delivery.md#describe-the-endpoint-in-openapi)
at `/docs`. A `HEAD /` probe checks the demo page without opening a store.
Use `POST` for `/chatkit`.

[Server integration guide](guides/respond-to-user-message.md)

## Store chat data

The demos use the [packaged SQLite store](api/turnspan/sqlite.md) for threads
and items. Both save to the working directory by default and use one demo owner.
In your own app, supply the authenticated user ID in the request context.
Configure [attachment storage](guides/upload-files.md)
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
and the text `Hello, world!`. The deterministic model runs without an API key.

Run `make browser-install` once to install Playwright's Chromium, then run
`make browser-check` to build a wheel and exercise the official ChatKit
component against that wheel on Python 3.14 and 3.15. These checks need
network access to download the migration wheel and load the component.

## Generate model responses

Stop the scripted demo before starting the [model-backed example](examples/model_quickstart.py)
on port 8000. Set `OPENAI_API_KEY` in your environment. This example sends
requests to your configured provider and can incur usage charges.
The demo defaults to `gpt-6.2-sol`. Set `TURNSPAN_DEMO_MODEL` before
starting Uvicorn to try `gpt-6.3-astra`, `gpt-6.1-terra` or `gpt-6-luna`.
Choose a [model](https://developers.openai.com/api/docs/guides/model-selection)
your project can access. An explicit
`create_app(model=...)` argument takes precedence over the environment.
This setting affects only the demo. You can also [check the model IDs](guides/let-users-pick-tools-and-models.md#check-the-model-ids-before-rollout)
before starting the server.

```sh
uv run --locked --isolated --no-dev --group demo --extra fastapi --extra sqlite \
  uvicorn docs.examples.model_quickstart:app --host 127.0.0.1 --port 8000
```

Open [the model demo](http://127.0.0.1:8000/) and send a message, then a
follow-up. The app streams the reply and stores the completed model exchange
separately from the visible transcript. To use a different SQLite file,
pass a `database` path to `create_app`.

The [app factory](examples/model_quickstart.py) creates the agent, client and SQLite store.

``` {.python}
--8<-- "docs/examples/model_quickstart.py"
```

The FastAPI adapter closes the stream when the client disconnects.
See [Model memory](concepts/model-memory.md) for what the next turn can recall
and [Respond to a user message](guides/respond-to-user-message.md) for server
configuration.
