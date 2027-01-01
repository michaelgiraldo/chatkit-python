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
It stops when it finds every ID and makes no inference requests.

By default, a scheduled shutdown is informational. To check a deployment
window in CI, pass the last day the models must remain available. For
example, this command fails if either model has an announced shutdown on
or before March 31, 2027.

```sh
uv run --locked --isolated --no-dev python -m docs.examples.check_models \
  --require-active-through 2027-03-31 gpt-6.2-sol gpt-6.3-astra
```

A `null` shutdown date means no shutdown has been announced. If the field
is missing or invalid, the date check is inconclusive. Check
[API deprecations](https://developers.openai.com/api/docs/deprecations#best-practices)
before proceeding.

| Exit code | What to do |
| --- | --- |
| `0` | All IDs were listed and passed any requested date check. Test the tools and inputs you intend to use. |
| `1` | A model was absent or failed the date check. Verify project access or choose a replacement. |
| `2` | The check was inconclusive. Review the error and retry. An incomplete catalog does not establish that a model is missing. |

Keep this check outside the request path. Being listed does not authorize
a user to select a model or guarantee that it supports a particular tool.

## Monitor model retirements in GitHub Actions

Turnspan's **Check model retirements** workflow checks the four example
picker IDs through 30 days from today (UTC), including the last day. It
runs on `main` each Monday at 09:17 UTC and before staging a release draft.
Run it manually on `main` to test the configuration. Pull requests,
verification-only runs and manual documentation deployments skip this check.

1. Set the repository Actions secret `TURNSPAN_MODEL_CATALOG_KEY` to a
   dedicated project key restricted to reading `GET /v1/models`. Only the
   listing step receives the key. This check makes no inference requests.
2. Inspect the workflow summary. If the secret is unset, the run warns
   that it skipped the check and allows the release to continue.
3. To require a check on every release, set the repository Actions variable
   `TURNSPAN_REQUIRE_MODEL_CHECK` to `true`. A missing key then blocks the
   draft. Leave it unset or set it to `false` to make the key optional.

With a key configured, a missing model, a shutdown within the window or
an inconclusive result blocks the draft. Review the summary and logs, fix
project access or update the picker, and rerun the check. The workflow
checks one project's catalog. Run the command above with your own project
and model IDs before deploying your app.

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
