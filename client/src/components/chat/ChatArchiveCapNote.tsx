/**
 * What the chat archive does not show.
 *
 * `list_chat_sessions` returns the 50 newest and says nothing about the rest
 * (server/loregarden/services/baxter_chat_service.py:350-361). That cap was
 * unreachable — 27 sessions in the busiest scope, measured 2026-12-04 — until a
 * Home send started creating a conversation of its own, so a full listing now
 * has to say it is a listing rather than the whole archive.
 *
 * One module for both surfaces that show the archive (`ChatHistoryRail` in the
 * dock, `ChatHistorySidebar` on the chat page): a note in one of them would
 * leave the other one lying.
 */

/** How many entries the listing returns, as the server's `limit` does. */
export const CHAT_ARCHIVE_PAGE_SIZE = 50;

/**
 * The note, under the last entry — where the operator asking "where is the
 * conversation I had last month" is looking.
 *
 * `count` is what the *listing* returned, not what a search narrowed it to: 50
 * came back whether or not one of them is on screen.
 */
export function ChatArchiveCapNote({
  count,
  className,
}: {
  count: number;
  className: string;
}) {
  if (count < CHAT_ARCHIVE_PAGE_SIZE) return null;
  return (
    <p className={className}>
      {`Showing your ${CHAT_ARCHIVE_PAGE_SIZE} most recent conversations.`}
    </p>
  );
}
