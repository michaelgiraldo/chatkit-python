<a id="turnspan-for-chatkit"></a>

# Turnspan development manual

--8<-- "README.md:intro"

## Start here

These guides describe Turnspan 16. Follow the [quickstart](quickstart.md) to run
a local chat, try a widget, and reopen a conversation. Then
[connect your agent and store](guides/respond-to-user-message.md) to your
own authenticated endpoint.

For an existing app, [migrate from Turnspan 15](migrations/15-to-16.md)
before opening your database. Constructing the SQLite store upgrades the file.

## Install from this checkout

With Python 3.14 or 3.15, install from the repository root. The OpenAI Agents
SDK is included. These extras add FastAPI integration and the SQLite store.
To use a published wheel, open the [release notes](https://github.com/michaelgiraldo/chatkit-python/releases/latest)
and check that the version matches your manual.

```sh
python -m pip install '.[fastapi,sqlite]'
```

[Choose install extras](guides/pin-the-fork.md#choose-install-extras) for your app.

## Project scope

| Turnspan handles | Your app supplies |
| --- | --- |
| ChatKit requests, streamed replies, widgets, and browser tool callbacks | An HTTP endpoint, authentication, and authorization |
| Agent runs, conversation history, retries, and resumed approvals | An agent, tools, model configuration, and approval policy |
| A conversation store interface and a SQLite implementation | Storage appropriate for your deployment and a place for uploaded files |

## Choose a guide

- [Understand model memory](concepts/model-memory.md) and [what the visitor sees](concepts/threads.md).
- [Add uploads](guides/upload-files.md), [handle widget actions](concepts/actions.md)
  or [pause for tool approval](guides/tool-approvals.md).
- [Handle HTTP requests and streams](guides/http-delivery.md).
- [Prepare an app for production](guides/prepare-your-app-for-production.md).
- [Troubleshoot a failed turn](guides/troubleshoot.md).
- [Look up a Python entry point](api/turnspan/index.md).
- [Upgrade from Turnspan 14](migrations/14-to-15.md) or read the [changelog](release.md).
