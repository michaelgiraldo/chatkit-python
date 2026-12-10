# Turnspan for ChatKit

--8<-- "README.md:intro"

## Install Turnspan in an app

--8<-- "README.md:stable-install"

## Try the demo

The guides on this site describe the checkout used to build it. In the
Turnspan 15 candidate, a single `Server(agent, store=store)` runs your
Agents SDK agent and serves its output to the ChatKit browser.

- [Run the local demo](quickstart.md) to try a widget, stop a streaming reply,
  or recall a tool result after reloading the page.
- [Migrate an app from Turnspan 14](release.md#upgrading-from-turnspan-14)
  for the new imports, server constructor, and SQLite upgrade steps.
- [Connect your agent and store](guides/respond-to-user-message.md) to an
  authenticated HTTP endpoint.

## Project scope

| Turnspan handles | Your application supplies |
| --- | --- |
| ChatKit requests, streamed replies, widgets, and browser tool callbacks | The HTTP endpoint, authentication, and authorization for each user |
| Running the agent and restoring the right model history for follow-ups, retries, and approvals | The agent, prompts, tools, model configuration, and approval policy |
| The conversation storage contract and a SQLite implementation | A database appropriate for the deployment and storage for uploaded files |

The [model memory guide](concepts/model-memory.md) explains what the agent
can recall. The [threads guide](concepts/threads.md) explains what a visitor
sees in the browser.

## Reference

- [Python API reference](api/turnspan/index.md)
- [Production setup and diagnostics](guides/prepare-your-app-for-production.md)
- [Release process, changelog, and earlier migrations](release.md)
- [Upstream ChatKit changes tracked by Turnspan](upstream-status.md)
- [ChatKit browser documentation](https://openai.github.io/chatkit-js/)
