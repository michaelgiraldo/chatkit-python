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

Choose the model IDs your app supports and mark one as the default. This
example offers GPT-6 Luna and GPT-6.2 Sol.
[OpenAI model selection](https://developers.openai.com/api/docs/guides/model-selection)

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

Read the selected model from `inference_options.model` and the selected
tool from `inference_options.tool_choice.id` when each is present. Validate
both against the models and tools the authenticated user may use. An app can keep a server per approved agent configuration,
sharing the same scoped store, and select it after parsing an incoming request.
Persist the selected configuration with the thread when a later retry or approval
must use the same tools. Configure each agent's model, tool list and handoffs
using the Agents SDK. Turnspan's default server runs its configured agent.
