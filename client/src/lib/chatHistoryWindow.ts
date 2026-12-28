import type { BaxterChatMessagePage, BaxterChatSnapshot } from "../api/chatTypes";

/**
 * A Baxter thread's snapshot carries only its newest page of messages; older
 * pages are fetched when the operator asks for them. Those older pages live
 * only in the client's cache, so every write of a fresh snapshot — a poll, or
 * the thread a mutation returns — has to keep them, or the history the
 * operator just scrolled back through vanishes on the next poll.
 *
 * `next` is the server's word on everything it carries. What it does not carry
 * is the run of messages before its first one: those are taken from `prev`
 * when `prev` holds `next`'s first message, which places them exactly. When it
 * does not (another thread, more turns since than one page holds), the older
 * pages cannot be joined without a gap, so they are dropped and offered again
 * as "Load earlier".
 */
export function mergeChatSnapshot(
  prev: BaxterChatSnapshot | undefined,
  next: BaxterChatSnapshot,
): BaxterChatSnapshot {
  // No `earlier_count` is a server that sent the whole thread: nothing to add.
  if (!prev || prev.id !== next.id || !next.earlier_count) return next;
  const first = next.messages[0];
  if (!first) return next;
  const at = prev.messages.findIndex((message) => message.id === first.id);
  if (at <= 0) return next;
  const kept = prev.messages.slice(0, at);
  return {
    ...next,
    messages: [...kept, ...next.messages],
    earlier_count: Math.max(0, next.earlier_count - kept.length),
  };
}

/**
 * Put an older page in front of the thread it was fetched for.
 *
 * `before` is the message the page was asked to precede. If the thread no
 * longer starts there — it was switched, or a poll could not join the history
 * — the page belongs to a different window and is not applied.
 */
export function prependEarlierPage(
  current: BaxterChatSnapshot | undefined,
  before: string,
  page: BaxterChatMessagePage,
): BaxterChatSnapshot | undefined {
  if (!current || current.messages[0]?.id !== before) return current;
  const present = new Set(current.messages.map((message) => message.id));
  return {
    ...current,
    messages: [...page.messages.filter((message) => !present.has(message.id)), ...current.messages],
    earlier_count: page.earlier_count,
  };
}
