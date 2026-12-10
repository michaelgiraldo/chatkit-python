# Let users pick tools and models

This guide shows how to expose a tool menu and model picker in the composer UI, read the user’s choices as inference options on the server, and select an authorized agent configuration for the request.

At a high level:

- `composer.tools` controls which tools appear in the composer tool menu (the plus button).
- `composer.models` controls which models appear in the model picker in the composer below the text input.
- The selected tool and model arrive as inference options on the submitted message.

## Configure tools in the composer

Configure the tools that should appear in the composer tool menu when you initialize ChatKit on the client:

```ts
const chatkit = useChatKit({
  // ...
  composer: {
    tools: [
      {
        id: "summarize",
        icon: "book-open",
        label: "Summarize",
        placeholderOverride: "Summarize the current page or document.",
      },
      {
        id: "search_tickets",
        icon: "search",
        label: "Search tickets",
        shortLabel: "Search",
        placeholderOverride: "Search support tickets for similar issues.",
      },
    ],
  },
});
```

Each entry defines a user-facing label/shortLabel and a stable `id` you’ll use on the server to decide how to handle the turn.

To add browser-handled slash commands to the composer, configure the
top-level [`commands` option](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/chatkitoptions/#commands).
Its `onSearch` and `onSelect` callbacks run in the frontend.

## Configure the model picker in the composer

This example defaults to GPT-6 Luna for high-volume requests and offers
GPT-6.2 Sol for more demanding work. [OpenAI model selection](https://developers.openai.com/api/docs/guides/model-selection)

```ts
const chatkit = useChatKit({
  // ...
  composer: {
    models: [
      {
        id: "gpt-6-luna",
        label: "GPT-6 Luna",
        default: true,
      },
      {
        id: "gpt-6.2-sol",
        label: "GPT-6.2 Sol",
      },
    ],
  },
});
```

The selected model id flows through to your server so you can route requests to the right underlying model or configuration.

## Apply model and tool choices in your app

The new message contains `inference_options.model` and `tool_choice`.
The browser's choices are suggestions. Validate both against the authenticated
user's allowlist. An app can keep a server per approved agent configuration,
sharing the same scoped store, and select it after parsing an incoming request.
Persist the selected configuration with the thread when a later retry or approval
must use the same tools. Configure each agent's model, tool list and handoffs
using the Agents SDK. Turnspan's default server runs its configured agent.
