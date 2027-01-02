---
template: home.html
---

<div class="ts-cover" markdown="1">
<a id="turnspan-for-chatkit"></a>

--8<-- "docs/_edition.md:cover"

</div>

<div class="ts-tasks" markdown="1">
<section class="ts-start" markdown="1">

## Start here

- [Quick start](quickstart.md)
  Run the local demo without an API key.
- [Python API reference](api/turnspan/index.md)
  Explore the Python API for building with Turnspan.
--8<-- "docs/_edition.md:upgrade"

</section>
<section class="ts-install" markdown="1">
<a id="install-from-this-checkout"></a>
<a id="install-turnspan-in-an-app"></a>

## Install in an app

Use Python 3.14 or 3.15. The pinned Agents SDK requires Git access to GitHub.

--8<-- "docs/_edition.md:label"

<details markdown="1">
<summary>Show command</summary>

--8<-- "docs/_edition.md:command"

The base package includes the OpenAI Agents SDK. Import `turnspan` in
Python. Add `templates` inside the brackets to load exported `.widget`
files. [Choose install extras](guides/pin-the-fork.md#choose-install-extras).

</details>

<dl aria-label="Optional integrations in this command">
  <dt><code>fastapi</code></dt>
  <dd>HTTP requests and streams</dd>
  <dt><code>sqlite</code></dt>
  <dd>Local conversation storage</dd>
</dl>

</section>
</div>

<div class="ts-guides" markdown="1">

## Project scope

| Turnspan handles | Your app supplies |
| --- | --- |
| ChatKit requests, streamed replies, widgets, and browser tool callbacks | An HTTP endpoint, authentication, and authorization |
| Agent runs, conversation history, retries, and resumed approvals | An agent, tools, model configuration, and approval policy |
| A conversation store interface and a SQLite implementation | Storage appropriate for your deployment and a place for uploaded files |

## Choose a guide

- [Connect your agent and store](guides/respond-to-user-message.md) to an authenticated endpoint.
- [Understand model memory](concepts/model-memory.md) and [what the visitor sees](concepts/threads.md).
- [Add uploads](guides/upload-files.md), [handle widget actions](concepts/actions.md)
  or [pause for tool approval](guides/tool-approvals.md).
- [Send a correction to a running agent](guides/respond-to-user-message.md#correct-a-running-agent).
- [Handle HTTP requests and streams](guides/http-delivery.md).
- [Prepare an app for production](guides/prepare-your-app-for-production.md).
- [Troubleshoot a failed turn](guides/troubleshoot.md) or [recover an interrupted run](guides/execution.md).
- [Look up a Python entry point](api/turnspan/index.md).
- Upgrade from [Turnspan 22](migrations/22-to-23.md),
  [Turnspan 21](migrations/21-to-22.md), [Turnspan 20](migrations/20-to-21.md),
  [Turnspan 19](migrations/19-to-20.md), [Turnspan 18](migrations/18-to-19.md),
  [Turnspan 17](migrations/17-to-18.md), [Turnspan 16](migrations/16-to-17.md),
  [Turnspan 15](migrations/15-to-16.md) or [Turnspan 14](migrations/14-to-15.md).
- Read the [changelog](release.md).

</div>
