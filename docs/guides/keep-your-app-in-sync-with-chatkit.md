# Keep your app in sync with ChatKit

Track the active thread and disable your app's controls while ChatKit is
loading or responding. The [React example](#wire-it-all-together-in-usechatkit)
combines the events into a single check for toolbar commands.

## Track the active thread

Use `onThreadChange` to mirror the active thread into your app state or
router. Save the ID under the current session and clear it on sign-out.
Resolve access again on the server when the user reopens the thread.

## Track loading and responding state

Listen for thread loading and response events to disable your toolbar while
ChatKit is busy.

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

See [Draft and send messages](let-your-app-draft-and-send-messages.md) for
examples of buttons that use these checks.
