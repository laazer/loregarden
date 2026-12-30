import type { ReactNode } from "react";

import { useHeldFailure } from "../../hooks/useHeldFailure";
import { LoadFailed } from "../garden/GardenState";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { StaleReadNotice } from "../ui/StaleReadNotice";

export interface SectionQuery {
  isPending: boolean;
  isError: boolean;
  error: unknown;
  isFetching: boolean;
  /** What the last good read returned. With it held, a failed re-read keeps the rows. */
  data?: unknown;
  refetch: () => Promise<unknown>;
}

interface DashboardSectionProps {
  id: string;
  title: string;
  /** Shown beside the title, e.g. "8 open". Omitted while the count is unknown. */
  count?: ReactNode;
  /** The section's own controls (a filter, a link), right of the title. */
  actions?: ReactNode;
  /** The read(s) this section renders; their loading and error states are drawn here. */
  queries: SectionQuery[];
  /** What is missing when a read fails, as it starts a sentence: "Pull requests". */
  what: string;
  /** What the reads vary on beside the workspace (a time window), so one window's failure is not shown under another. */
  subject?: string;
  /** True when the data loaded and there is nothing to show. */
  empty: boolean;
  /** The garden state drawn in the rows' place: `NothingYet`, `AllClear` or `NoMatches`. */
  emptyState: ReactNode;
  skeletonRows?: number;
  children: ReactNode;
}

/**
 * One dashboard section and its five states.
 *
 * Every section reads its own endpoint, so one slow or failing read (GitHub,
 * typically) leaves the rest of the page usable. A failure is drawn in place,
 * naming what failed with a retry, rather than as a toast that is gone before
 * the operator scrolls to the empty box it explains. A re-read that fails over
 * rows already here keeps them, under a notice.
 */
export function DashboardSection({
  id,
  title,
  count,
  actions,
  queries,
  what,
  subject = "",
  empty,
  emptyState,
  skeletonRows = 4,
  children,
}: DashboardSectionProps) {
  const failed = queries.find((query) => query.isError);
  const failure = useHeldFailure(
    { isError: failed !== undefined, error: failed?.error, isFetching: queries.some((query) => query.isFetching) },
    subject,
  );
  const blocked = failure !== null && queries.some((query) => query.data === undefined);
  const retry = () => Promise.all(queries.filter((query) => query.isError).map((query) => query.refetch()));
  const pending = queries.some((query) => query.isPending);
  const headingId = `${id}-heading`;

  let body: ReactNode;
  if (blocked) {
    body = <LoadFailed line what={what} error={failure.error} onRetry={retry} />;
  } else if (pending) {
    body = <PaneSkeleton variant="list" rows={skeletonRows} label={`Loading ${title.toLowerCase()}…`} />;
  } else if (empty) {
    body = emptyState;
  } else {
    body = children;
  }

  return (
    <section className="wsd-section" aria-labelledby={headingId}>
      <header className="wsd-section-header">
        {/* Focusable by script only: where focus goes when a control in the body removes itself. */}
        <h2 id={headingId} tabIndex={-1}>
          {title}
          {count !== undefined && !pending && !blocked ? <span className="wsd-section-count"> {count}</span> : null}
        </h2>
        {actions ? <div className="wsd-section-actions">{actions}</div> : null}
      </header>
      {failure && !blocked ? (
        <StaleReadNotice
          lead={`${what} may be out of date: the last refresh failed.`}
          error={failure.error}
          fallback="The server did not answer."
        />
      ) : null}
      {body}
    </section>
  );
}
