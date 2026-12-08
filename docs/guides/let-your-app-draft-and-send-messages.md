# Let your app draft and send messages

Use ChatKit’s commands to let your app pre-fill the composer and send messages programmatically for quick replies, “ask again” buttons, or deep links from the rest of your UI.

At a high level:

- `setComposerValue` lets your app draft or edit the pending message.
- `sendUserMessage` lets your app send a message without the user pressing Enter.

## Get ChatKit commands from `useChatKit`

Destructure the commands alongside the `control` object you pass into
`<ChatKit />`. Enable your controls after ChatKit is ready and while it is
idle. Both commands return promises. Handle rejected calls with your app's
error handler. [ChatKit lifecycle events](keep-your-app-in-sync-with-chatkit.md)

This example uses the same self-hosted API configuration as the
[production guide](prepare-your-app-for-production.md#domain-keys) and the
two button components below.

```tsx
import {useState} from "react";
import {ChatKit, useChatKit} from "@openai/chatkit-react";

export function Inbox({
  backendUrl,
  domainKey,
  onCommandError,
}: {
  backendUrl: string;
  domainKey: string;
  onCommandError: (error: unknown) => void;
}) {
  const [isReady, setIsReady] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [isResponding, setIsResponding] = useState(false);
  const {control, setComposerValue, sendUserMessage} = useChatKit({
    api: {url: backendUrl, domainKey},
    onReady: () => setIsReady(true),
    onThreadLoadStart: () => setIsLoading(true),
    onThreadLoadEnd: () => setIsLoading(false),
    onResponseStart: () => setIsResponding(true),
    onResponseEnd: () => setIsResponding(false),
  });
  const canRunCommand = isReady && !isLoading && !isResponding;

  return (
    <>
      <QuickReplies
        setComposerValue={setComposerValue}
        canRunCommand={canRunCommand}
        onCommandError={onCommandError}
      />
      <ContactSupportButton
        sendUserMessage={sendUserMessage}
        canRunCommand={canRunCommand}
        onCommandError={onCommandError}
      />
      <ChatKit control={control} />
    </>
  );
}
```

## Draft messages with `setComposerValue`

Use `setComposerValue` to pre-fill or update the composer text from your own UI:

- Quick-reply chips that insert a suggested reply.
- “Ask again with more detail” buttons that tweak the last question.
- Deep links from outside the chat that open a specific prompt.

```tsx
function QuickReplies({
  setComposerValue,
  canRunCommand,
  onCommandError,
}: {
  setComposerValue: (params: {text: string}) => Promise<void>;
  canRunCommand: boolean;
  onCommandError: (error: unknown) => void;
}) {
  return (
    <div className="quick-replies">
      <button
        disabled={!canRunCommand}
        onClick={() =>
          void setComposerValue({text: "Can you summarize this thread?"}).catch(onCommandError)
        }
      >
        Summarize this thread
      </button>
      <button
        disabled={!canRunCommand}
        onClick={() =>
          void setComposerValue({text: "Explain this like I'm five."}).catch(onCommandError)
        }
      >
        Explain like I'm five
      </button>
    </div>
  );
}
```

This call updates the draft. The user can edit it before sending.

## Send messages with `sendUserMessage`

Use `sendUserMessage` when your app needs to initiate a turn directly—for example, from a custom toolbar button or a widget action handled on the client.

```tsx
function ContactSupportButton({
  sendUserMessage,
  canRunCommand,
  onCommandError,
}: {
  sendUserMessage: (params: {text: string; newThread?: boolean}) => Promise<void>;
  canRunCommand: boolean;
  onCommandError: (error: unknown) => void;
}) {
  return (
    <button
      disabled={!canRunCommand}
      onClick={() =>
        void sendUserMessage({text: "I need help with my billing.", newThread: true})
          .catch(onCommandError)
      }
    >
      Contact support
    </button>
  );
}
```

You can also rely on the current active thread when calling `sendUserMessage` without `newThread: true`.

