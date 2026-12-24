import type { BaxterChatSessionBinding } from "../../../hooks/useBaxterChatSession";
import { isTurnInFlight } from "../../../lib/chatSession";
import { DRIVE_TO_DONE_PROMPT } from "../../../lib/dockChatPrompts";
import { Button } from "../../ui/Button";

/** Sends the initiative's thread one message to finish it; no switch is changed. */
export function AskBaxterToFinish({
  chat,
  onSent,
}: {
  chat: Pick<BaxterChatSessionBinding, "send" | "isBusy" | "isSending" | "runStatus">;
  onSent?: () => void;
}) {
  const busy = isTurnInFlight(chat);
  const ask = () =>
    void chat.send(DRIVE_TO_DONE_PROMPT).then(onSent, () => {
      // silent-ok: send is a mutation with meta.errorTitle, so the global
      // MutationCache toast reports a message that did not go.
    });
  return (
    <Button
      variant="secondary"
      compact
      disabled={busy}
      title={
        busy
          ? "Baxter is working; this is available when the turn ends"
          : "Send Baxter one message to finish this initiative. It changes neither switch."
      }
      onClick={ask}
    >
      {busy ? "Baxter is working…" : "Ask Baxter to finish this"}
    </Button>
  );
}
