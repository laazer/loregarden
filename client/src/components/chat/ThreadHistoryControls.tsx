import type { ChatEarlierHistory } from "../../lib/chatSession";
import { Button } from "../ui/Button";
import "./ThreadHistoryControls.css";

/**
 * The top of a paged thread: how much older history is still on the server,
 * and the one action that brings the next page of it in. Renders nothing once
 * the thread's first message is loaded.
 */
export function EarlierHistoryRow({ history }: { history: ChatEarlierHistory | undefined }) {
  if (!history || history.count <= 0) return null;
  return (
    <div className="lg-chat-history-edge">
      <Button
        variant="secondary"
        compact
        onClick={history.load}
        disabled={history.loading}
        aria-busy={history.loading || undefined}
      >
        {history.loading
          ? "Loading earlier messages…"
          : `Load earlier messages (${history.count} more)`}
      </Button>
    </div>
  );
}

/**
 * A way back to the newest turn for an operator reading history.
 *
 * Always mounted, at the end of the list, so its sticky box holds the bottom
 * edge of the scroller while the button inside comes and goes: the list's
 * height, which the stick-to-bottom follow watches, never changes with it.
 */
export function JumpToLatest({ visible, onJump }: { visible: boolean; onJump: () => void }) {
  return (
    <div className="lg-chat-jump-dock">
      {visible ? (
        <Button variant="secondary" compact className="lg-chat-jump" onClick={onJump}>
          ↓ Jump to latest
        </Button>
      ) : null}
    </div>
  );
}
