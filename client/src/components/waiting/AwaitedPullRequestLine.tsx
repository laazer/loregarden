import type { AwaitedPullRequest, AwaitedPullRequestState } from "../../api/waitingApi";

/** What each answer means for the ticket, not GitHub's word for it. */
const STANDING: Record<AwaitedPullRequestState, string> = {
  not_opened: "not opened yet",
  open: "open: the ticket resumes when it merges",
  merged: "merged: the ticket resumes on the next check",
  closed: "closed without merging: wake the ticket or name another",
  unreadable: "could not be read",
};

const CHECKED_AT: Intl.DateTimeFormatOptions = {
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
};

const ATTENTION: ReadonlySet<AwaitedPullRequestState> = new Set(["closed", "unreadable"]);

/** The pull request a parked ticket waits for, and what GitHub last said of it. */
export function AwaitedPullRequestLine({ pr }: { pr: AwaitedPullRequest }) {
  const attention = pr.state !== null && ATTENTION.has(pr.state);
  return (
    <p className={`waiting-row-pr${attention ? " waiting-row-pr--attention" : ""}`}>
      {pr.url ? (
        <a href={pr.url} target="_blank" rel="noreferrer" title={pr.title ?? undefined}>
          {pr.ref}
        </a>
      ) : (
        <span>{pr.ref}</span>
      )}
      {": "}
      {pr.state ? STANDING[pr.state] : "not checked yet"}
      {pr.detail ? ` (${pr.detail})` : null}
      {pr.checked_at ? (
        <span className="waiting-row-pr-checked">
          Checked {new Date(pr.checked_at).toLocaleString(undefined, CHECKED_AT)}
        </span>
      ) : null}
    </p>
  );
}
