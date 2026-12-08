# Keep your app in sync with ChatKit

Use ChatKit’s client events to mirror runtime state into your host app so you can restore threads, gate your own UI, and safely call imperative helpers.

At a high level:

- Track the active `threadId` so you can restore the same thread after navigation or reloads.
- Track loading and responding state to disable your own controls while ChatKit is busy.

## Track the active thread

Use `onThreadChange` to mirror ChatKit’s active thread into your own app state or router. Persist the `threadId` wherever you keep session state (for example, URL params, Redux, or local storage) so you can restore it later.

## Track loading and responding state

ChatKit exposes lifecycle events for thread loading and response streaming. Use them to:

- Disable custom toolbars, buttons, or navigation while a response is in flight.
- Avoid calling imperative helpers while ChatKit is already doing work.

Use `onHistoryOpen` and `onHistoryClose` in React to mirror the history panel
into host navigation. With the web component, listen for
[`chatkit.history.open` and `chatkit.history.close`](https://openai.github.io/chatkit-js/api/openai/chatkit/type-aliases/chatkitevents/#chatkithistoryopen).

## Wire it all together in `useChatKit`

This React inbox mirrors thread changes and loading state. Supply your app's
`Toolbar`, persist the ID reported by `onActiveThreadChange`, and pass it back
as `savedThreadId` when mounting a new instance.

```tsx
import {useState} from "react";
import {ChatKit, useChatKit} from "@openai/chatkit-react";

export function Inbox({
  backendUrl,
  domainKey,
  savedThreadId,
  onActiveThreadChange,
  onCommandError,
}: {
  backendUrl: string;
  domainKey: string;
  savedThreadId: string | null;
  onActiveThreadChange: (threadId: string | null) => void;
  onCommandError: (error: unknown) => void;
}) {
  const [isReady, setIsReady] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [isResponding, setIsResponding] = useState(false);
  const {
    control,
    sendUserMessage,
    focusComposer,
    setThreadId,
  } = useChatKit({
    api: {url: backendUrl, domainKey},
    initialThread: savedThreadId,

    onReady: () => setIsReady(true),
    onThreadChange: ({threadId}) => onActiveThreadChange(threadId),

    onThreadLoadStart: () => setIsLoading(true),
    onThreadLoadEnd: () => setIsLoading(false),

    onResponseStart: () => setIsResponding(true),
    onResponseEnd: () => setIsResponding(false),
  });

  const canRunCommand = isReady && !isLoading && !isResponding;

  return (
    <>
      <Toolbar
        disabled={!canRunCommand}
        onNewThread={() => {
          if (canRunCommand) void setThreadId(null).catch(onCommandError);
        }}
        onFocusComposer={() => {
          if (canRunCommand) void focusComposer().catch(onCommandError);
        }}
        onSendQuickMessage={(text: string) => {
          if (canRunCommand) void sendUserMessage({text}).catch(onCommandError);
        }}
      />
      <ChatKit control={control} />
    </>
  );
}
```

## Guard imperative helpers when ChatKit is busy

Commands such as `sendUserMessage`, `focusComposer`, and `setThreadId` return
promises. Wait for `onReady`, use your mirrored loading and response state, and
handle rejected promises in the host app. Disable your command controls
while ChatKit is busy and show loading feedback based on its lifecycle events.

## Hook in your own UI state

Once you have `threadId`, `isLoading`, and `isResponding` mirrored into your app, use them to drive your own UI; for example, disabling controls while ChatKit is busy or restoring the last active thread after navigation or reloads.

