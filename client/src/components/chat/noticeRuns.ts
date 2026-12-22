import type { ChatMessageView } from "./chatUtils";

/**
 * Runs of the control plane's plain notices, so a thread shows one row for
 * many.
 *
 * A notice is a `system` message with nothing but text: a background job that
 * finished without starting a turn ("This thread has continued 3 times in a
 * row…"), a wait that timed out, Drive turning itself off, a publish summary
 * with no card. Each says the same kind of thing, and on 2026-12-15 the Drive
 * thread held 49 of them in a row, a wall the operator had to scroll past to
 * reach anything said to them.
 *
 * A `system` message carrying a card is not a notice: an agent's question is
 * posted that way, and it waits on the operator. A Drive wake (`wake`) has its
 * own row.
 */
export type ThreadItem =
  | { kind: "message"; message: ChatMessageView }
  | { kind: "notices"; messages: ChatMessageView[] };

export function isPlainNotice(message: ChatMessageView): boolean {
  if (message.role !== "system" || message.wake) return false;
  return (message.parts ?? []).every((part) => part.primitive === "text");
}

/** The thread in order, with each run of two or more plain notices as one item. */
export function groupNoticeRuns(messages: readonly ChatMessageView[]): ThreadItem[] {
  const items: ThreadItem[] = [];
  let run: ChatMessageView[] = [];
  const flush = () => {
    if (run.length === 1) items.push({ kind: "message", message: run[0] });
    else if (run.length > 1) items.push({ kind: "notices", messages: run });
    run = [];
  };
  for (const message of messages) {
    if (isPlainNotice(message)) {
      run.push(message);
      continue;
    }
    flush();
    items.push({ kind: "message", message });
  }
  flush();
  return items;
}
