import { useQuery } from "@tanstack/react-query";

import { mergeQueueApi, mergeQueueKeys, type MergeQueueCheck, type MergeQueueEntry } from "../../api/mergeQueueApi";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import { QUEUE_REFETCH_MS, isStopped } from "./mergeQueueLabels";
import { LoadFailed } from "../garden/GardenState";

/** Names shown before the rest are counted; the leaves still show every check. */
const NAMED = 4;

function isGreen(check: MergeQueueCheck): boolean {
  return check.outcome === "passing" || check.outcome === "skipped";
}

/** The checks as a sprig: a green leaf passed, a red one failed, a bud is still to come. */
function CheckSprig({ checks }: { checks: readonly MergeQueueCheck[] }) {
  const width = 12 + checks.length * 9;
  return (
    <svg className="mq-sprig" viewBox={`0 0 ${width} 26`} width={width} height="26" aria-hidden focusable="false">
      <path className="mq-sprig-stem" d={`M1 14 Q ${width / 2} 11, ${width - 4} 13`} />
      {checks.map((check, index) => {
        const lift = index % 2 === 0 ? 1 : -1;
        return (
          <path
            key={check.name}
            className="mq-sprig-leaf"
            data-outcome={check.outcome}
            transform={`translate(${4 + index * 9} 13) scale(1 ${lift})`}
            d={
              isGreen(check) || check.outcome === "failing"
                ? "M0 0 C 0 -6, 4 -10.5, 10 -11 C 10 -5, 6 -0.5, 0 0 Z"
                : "M0 0 C -1 -3, 1 -6, 4 -7 C 5 -4, 3 -1, 0 0 Z"
            }
          />
        );
      })}
    </svg>
  );
}

/**
 * The checks an entry waits on, or the ones that stopped it.
 *
 * Drawn, with only the ones that are not green named: thirteen names in a
 * sentence hid the three that mattered. Each name opens its run on GitHub. From
 * GitHub when `live`, else as the loop last recorded them.
 */
export function EntryChecks({ entry, live = true }: { entry: MergeQueueEntry; live?: boolean }) {
  const stopped = isStopped(entry.state);
  const detail = useQuery({
    queryKey: mergeQueueKeys.entry(entry.id, live),
    queryFn: () => mergeQueueApi.entry(entry.id, live),
    refetchInterval: QUEUE_REFETCH_MS,
    // The panel draws its own failure, with a retry.
    meta: { suppressErrorToast: true },
  });
  // This query sets no `staleTime` or `placeholderData`, and
  // `createQueryClient()` defaults only `retry`, so a failed RE-READ
  // keeps `data` and sets `status: "error"`. Guarded on the read's own checks,
  // a failure over checks already on screen keeps them and says so below;
  // guarded on `isError` it threw away the content this exists to show, for a
  // read that is about to be attempted again anyway.
  const failure = usePolledReadFailure(detail, entry.id, (detail.data?.checks.length ?? 0) > 0);

  if (detail.isPending) return <p className="mq-note">Reading its checks…</p>;
  if (failure.blocking) {
    return (
      <LoadFailed line what="Its checks" error={failure.blocking.error} onRetry={detail.refetch} />
    );
  }
  // `?? []` because the branch above no longer narrows `data` for TypeScript.
  // "Every required check passed" must not render over a failing read, and the
  // branch above is what stops it: zero checks read, then a failure, has
  // nothing to protect and takes the pane.
  const checks = detail.data?.checks ?? [];
  const wanted = checks.filter((check) => (stopped ? check.outcome === "failing" : !isGreen(check)));
  // A conflict, say, stopped before any check failed: its headline is the whole story.
  if (stopped && wanted.length === 0) return null;
  // What failed comes first: on a live entry it is why the wait is pointless.
  const named = [...wanted].sort((a, b) => Number(b.outcome === "failing") - Number(a.outcome === "failing")).slice(0, NAMED);
  return (
    <>
      {wanted.length === 0 ? (
        <p className="mq-note">
          {checks.length === 0 && !live
            ? "Its checks have not been recorded yet; the next cycle reads them."
            : "Every required check passed; landing next cycle."}
        </p>
      ) : (
        <div className="mq-checks">
          <CheckSprig checks={checks} />
          <p className="mq-check-names">
            <span>{stopped ? "Failed" : "Waiting on"}</span>{" "}
            {named.map((check) => (
              <CheckName key={check.name} check={check} />
            ))}
            {wanted.length > named.length ? <span>{`and ${wanted.length - named.length} more`}</span> : null}
          </p>
        </div>
      )}
      {failure.stale && (
        <StaleReadNotice
          lead="These checks may be out of date — the last re-read failed."
          error={failure.stale.error}
          fallback="GitHub did not answer."
          testId="head-checks-refresh-failed"
        />
      )}
    </>
  );
}

function CheckName({ check }: { check: MergeQueueCheck }) {
  const said = <span className="garden-sr">{` (${check.outcome})`}</span>;
  return check.url ? (
    <a className="mq-check" data-outcome={check.outcome} href={check.url} target="_blank" rel="noreferrer">
      {check.name}
      {said}
    </a>
  ) : (
    <span className="mq-check" data-outcome={check.outcome}>
      {check.name}
      {said}
    </span>
  );
}
