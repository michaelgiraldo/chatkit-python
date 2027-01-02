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
A presence check stops after the page containing the last requested ID.
The check makes no inference requests.

By default, a scheduled shutdown is informational. To check a deployment
window in CI, pass the last day the models must remain available. For
example, this command fails if either model has an announced shutdown on
or before March 31, 2027.

```sh
uv run --locked --isolated --no-dev python -m docs.examples.check_models \
  --require-active-through 2027-03-31 gpt-6.2-sol gpt-6.3-astra
```

Date checks read all advertised pages, even after finding every ID.
A `null` shutdown date means no shutdown has been announced. A missing
or invalid date field, conflicting records for one requested ID, or
interrupted pagination makes the check inconclusive. Check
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

The [Check model retirements workflow](https://github.com/michaelgiraldo/chatkit-python/actions/workflows/model-retirements.yml)
looks 30 days ahead (including the last day, UTC) for the four example
picker IDs. It runs on `main` each Monday at 09:17 UTC, on manual dispatch
and when changes to the picker guide, monitor, package metadata or
lockfile land on `main`.
Pull requests never run the workflow. Releases proceed independently.

The catalog job exchanges its GitHub identity for a short-lived OpenAI token
and reads `GET /v1/models`. It makes no inference requests. The catalog reflects
one project’s access. Check your own project before deploying an app.

### Follow the picker issue

If a completed check finds a missing ID or a shutdown within the window,
the bot opens one public issue, **Review model availability for the
example picker**. The report lists affected IDs and announced shutdown
dates and links to the run that found the change. An absent ID can
reflect the project’s permissions. Verify access before changing the picker.

The bot updates the report only when findings change. A complete check
with no findings closes the issue. If a problem returns, the bot reopens
the same issue. Skipped or inconclusive checks leave it untouched.
The workflow never replaces a model.

### Configure the monitor

1. Follow the [OpenAI federation guide for GitHub Actions](https://developers.openai.com/api/docs/guides/workload-identity-federation/github-actions).
   Use `https://token.actions.githubusercontent.com` as the issuer and
   a dedicated audience. Map a dedicated project service account with
   **Restricted** permissions. Set **List models** to **Read** and leave
   all other controls at **None**.
2. Require exact matches on the [GitHub claims](https://docs.github.com/en/actions/reference/security/oidc)
   `repository_id` and `repository_owner_id`, `ref` equal to `refs/heads/main`
   and `workflow_ref` equal to
   `michaelgiraldo/chatkit-python/.github/workflows/model-retirements.yml@refs/heads/main`.
   Review the mapping before renaming or transferring the repository.
3. Set the repository’s Actions **variables** `TURNSPAN_OPENAI_IDENTITY_PROVIDER_ID`,
   `TURNSPAN_OPENAI_SERVICE_ACCOUNT_ID` and `TURNSPAN_OPENAI_OIDC_AUDIENCE`
   to the provider ID, service account ID and exact audience. No OpenAI
   API key is needed in GitHub.
4. Run **Check model retirements** on `main` and read the job summary.
   A successful job can still contain an advisory warning.

| Summary | What to check |
| --- | --- |
| Passed | All four IDs were listed with no announced shutdown in the window. |
| Unavailable or scheduled to shut down | Check project access and the listed dates before replacing a picker option. |
| Inconclusive | Check the identity mapping, catalog permissions, API availability and shutdown metadata. |
| Skipped | Check the three Actions variables. The job made no catalog request. |

A revision mismatch stops the monitor before it requests credentials.
The workflow uses `--github-actions` to distinguish a completed finding
(exit `3`) from a script failure. The local commands above keep their
usual exit codes.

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
