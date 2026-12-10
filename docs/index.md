# Turnspan for ChatKit

--8<-- "README.md:start-here"

## Documentation

These guides and API reference describe the checkout that built this site. For
a stable install, use the matching source docs linked above. If you are testing
a local candidate, read the guides from that checkout.

- [Try the demo and connect a model](quickstart.md)
- [Core concepts](concepts/threads.md)
- [Respond to a user message](guides/respond-to-user-message.md)
- [Prepare your app for production](guides/prepare-your-app-for-production.md)
- [API reference](api/turnspan/index.md)
- [Migrate from Turnspan 14 to the Turnspan 15 candidate](release.md#upgrading-from-turnspan-14)
- [Upgrade from Turnspan 13 to 14](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/release.md#upgrading-from-turnspan-13)
- [ChatKit JS docs](https://openai.github.io/chatkit-js/)
- [Changelog](release.md)
- [Upstream status](upstream-status.md)

## Project scope

Turnspan connects the ChatKit browser component to an application-owned
Python backend. It handles ChatKit requests, thread and widget events,
stream cleanup, and the lifecycle of browser tools. It supplies a SQLite store
for local and single-host applications and defines the contract for custom stores.
The server runs an Agents SDK agent and keeps private model history across turns, retries and approved continuations. See [Model memory](concepts/model-memory.md).

Each application defines its responses, authentication, models, and
provider configuration. Prompts, lead routing, other business rules, and
app-specific tests belong with the application.

When proposing a change for Turnspan, ask whether a second application
would need the same ChatKit server behavior. A browser tool result reaching
the right pending call is a shared SDK behavior. What a business does with
that result is an application decision.
