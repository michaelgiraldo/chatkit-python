# Let users pick tools and models

ChatKit's composer lets users request a tool or model. Turnspan saves those
choices with the message. Your app must authorize and route them. Without
app routing, the server runs its configured agent for every selection.

## Configure tools in the composer

Set `composer.tools` to populate the tool menu. Each entry needs a stable
ID so the server can recognize the selection.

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

To add browser-handled slash commands to the composer, configure the
top-level [`commands` option](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/chatkitoptions/#commands).
Its `onSearch` and `onSelect` callbacks run in the frontend.

## Configure the model picker in the composer

Choose the model IDs your app supports and mark one as the default. This
example offers GPT-6 Luna for focused tasks, GPT-6.1 Terra for visual
reasoning, GPT-6.2 Sol for everyday work and GPT-6.3 Astra for complex
reasoning. Use the
[model selection guide](https://developers.openai.com/api/docs/guides/model-selection)
to choose options for your workload.

```ts
const chatkit = useChatKit({
  // ...
  composer: {
    models: [
      {
        id: "gpt-6-luna",
        label: "GPT-6 Luna",
      },
      {
        id: "gpt-6.1-terra",
        label: "GPT-6.1 Terra",
      },
      {
        id: "gpt-6.2-sol",
        label: "GPT-6.2 Sol",
        default: true,
      },
      {
        id: "gpt-6.3-astra",
        label: "GPT-6.3 Astra",
      },
    ],
  },
});
```

## Check the model IDs before rollout

From a checkout, set `OPENAI_API_KEY` for the project that will serve the
requests. Run this check in your terminal with the IDs you plan to offer.

```sh
uv run --locked --isolated --no-dev python -m docs.examples.check_models \
  gpt-6-luna gpt-6.1-terra gpt-6.2-sol gpt-6.3-astra
```

The [example](../examples/check_models.py) uses the SDK to page through
[the model catalog](https://developers.openai.com/api/reference/resources/models/methods/list)
and prints only the requested IDs and any announced shutdown dates.
It stops when it finds every ID. It makes no inference requests.

| Exit code | What to do |
| --- | --- |
| `0` | All IDs were listed. Check any shutdown dates and test the tools and inputs you intend to use. |
| `1` | At least one ID was absent. Verify the ID and the project's access. |
| `2` | The check could not complete. Check the command, credentials and connection before trying again. |

Keep this check outside the request path. Being listed does not authorize
a user to select a model or guarantee that it supports a particular tool.

## Apply model and tool choices in your app

1. For `threads.create` and `threads.add_user_message`, read
   `request.params.input.inference_options` on the [parsed request](../api/turnspan/protocol.md).
   Both `model` and `tool_choice` can be absent. Read `tool_choice.id` only
   when a tool was selected.
2. Check the requested model and tool together against the caller's allowed
   configurations. Choose an authorized default for omitted choices.
3. Route the request to a server with the corresponding Agents SDK agent,
   model, tools, and handoffs. These servers can share a scoped store.
4. Record the configuration for the originating message or turn. A retry,
   review, or browser tool callback may arrive after a restart without a new
   composer selection. Recheck permissions before using the saved choice.
