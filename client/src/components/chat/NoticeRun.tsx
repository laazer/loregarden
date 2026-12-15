import { useId, useState, type ReactNode } from "react";

import { Button } from "../ui/Button";
import type { ChatMessageView } from "./chatUtils";
import "./NoticeRun.css";

/**
 * A run of the control plane's plain notices (`groupNoticeRuns`), as one row.
 *
 * The newest notice is drawn in full: it is the one that says what the thread
 * is doing now, and its "ask again" is the action. The earlier ones wait behind
 * one toggle and, opened, are drawn exactly as a lone notice is.
 */
export function NoticeRun({
  messages,
  renderTurn,
}: {
  messages: readonly ChatMessageView[];
  renderTurn: (message: ChatMessageView) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const earlier = messages.slice(0, -1);
  const newest = messages[messages.length - 1];
  const count = earlier.length;
  return (
    <div className="lg-notice-run">
      <Button
        variant="plain"
        compact
        className="lg-notice-run-toggle"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen((was) => !was)}
      >
        {open
          ? `Hide ${count} earlier notice${count === 1 ? "" : "s"}`
          : `${count} earlier notice${count === 1 ? "" : "s"} from Loregarden`}
      </Button>
      <div id={listId} className="lg-notice-run-earlier" hidden={!open}>
        {open ? earlier.map((message) => renderTurn(message)) : null}
      </div>
      {renderTurn(newest)}
    </div>
  );
}
