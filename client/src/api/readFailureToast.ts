import type { Query, QueryClient } from "@tanstack/react-query";

import { failureReason } from "../lib/failureReason";
import { describeError, dismissToastGroup, hasToastGroup, pushToast } from "../state/toastStore";

/**
 * One toast for every read that has nothing to show.
 *
 * An outage fails every read on the page at once. A toast each filled the stack
 * and, on a phone, covered the page that was already saying what did not load.
 */
const READ_FAILURES = "read-failures";

const FOLDED_TITLE = "Parts of this page didn’t load";

/**
 * Bounded, unlike every other error toast: a cold-cache load failure carries
 * nothing a person pressed and re-reports itself on the next poll, so left
 * sticky an outage would park it in the corner of every screen.
 */
const READ_FAILURE_MS = 9000;

/**
 * Failed, and still without data. `errorUpdateCount` rather than `status`: a
 * failed read goes back to `pending` while it is asked again, and would drop
 * out of the toast and back in on every poll.
 */
function isUnread(query: Query): boolean {
  return query.state.data === undefined && query.state.errorUpdateCount > 0 && !query.meta?.suppressErrorToast;
}

function titleOf(query: Query): string {
  return `${query.meta?.errorTitle ?? "Load"} failed`;
}

/** A read failed with nothing cached: raise the toast, or fold into the one already up. */
export function reportReadFailure(client: QueryClient, failed: Query, error: unknown): void {
  // The reads a mounted view still wants, so a page the operator left adds nothing.
  const unread = client
    .getQueryCache()
    .getAll()
    .filter((query) => query === failed || (query.isActive() && isUnread(query)));
  const titles = new Set(unread.map(titleOf));
  // A read being asked again has its error cleared, so it has no words to add.
  const answered = unread.filter((query) => query.state.error !== null);
  const lines = new Set(answered.map((query) => `${titleOf(query)}: ${describeError(query.state.error)}`));

  // Once folded it stays folded: the words must not swap as each read is asked again.
  if (titles.size <= 1 && lines.size <= 1 && !hasToastGroup(READ_FAILURES, FOLDED_TITLE)) {
    pushToast({
      group: READ_FAILURES,
      title: titleOf(failed),
      message: describeError(error),
      duration: READ_FAILURE_MS,
    });
    return;
  }
  const reasons = new Set(answered.map((query) => failureReason(query.state.error)));
  pushToast({
    group: READ_FAILURES,
    title: FOLDED_TITLE,
    message: reasons.size === 1 ? [...reasons][0] : "Something went wrong.",
    copyMessage: [...lines].join("\n"),
    duration: READ_FAILURE_MS,
  });
}

/** A read answered: once none is left without data, the toast has nothing to say. */
export function settleReadFailure(client: QueryClient): void {
  if (!hasToastGroup(READ_FAILURES)) return;
  if (!client.getQueryCache().getAll().some(isUnread)) dismissToastGroup(READ_FAILURES);
}
