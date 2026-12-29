import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { canaryApi, canaryKeys } from "../../api/canaryApi";
import { canaryOffReason, canaryStartTime, canaryTokens, canaryWallTime } from "../../lib/canaryStatus";
import { CanaryCause, CanaryOutcomeLabel, CanaryTicket } from "../canary/CanaryCell";
import { Button } from "../ui/Button";
import { DashboardSection } from "./DashboardSection";

interface CanarySectionProps {
  workspaceSlug: string;
}

/**
 * "Is this workspace's workflow still working end to end, and if not, where
 * does it break and since when?"
 *
 * One row per night, newest first: where it stopped, in its own words, and its
 * ticket while it still exists (a pass purges its own; a failure's stays until
 * someone clears it). A table, because the nights are compared down the Result
 * and cost columns. The last week shows; the rest of the month is one click on.
 */
/** Nights shown before "Show earlier nights": the week the Workspaces table's strip shows. */
const RECENT_NIGHTS = 7;

export function CanarySection({ workspaceSlug }: CanarySectionProps) {
  const [showAll, setShowAll] = useState(false);
  const query = useQuery({
    queryKey: canaryKeys.workspace(workspaceSlug),
    queryFn: () => canaryApi.workspace(workspaceSlug),
  });
  const history = query.data;
  const nights = history?.nights ?? [];
  const off = history ? canaryOffReason(history.switch) : null;
  const passed = nights.filter((night) => night.status === "passed").length;
  const shown = showAll ? nights : nights.slice(0, RECENT_NIGHTS);
  const earlier = nights.length - RECENT_NIGHTS;

  const table = (
    <>
      <div className="wsd-table-wrap wsd-table-wrap--bounded">
        <table className="wsd-table">
          <caption className="visually-hidden">Nightly canaries, newest first</caption>
          <thead>
            <tr>
              <th scope="col" aria-sort="descending">
                Night
              </th>
              <th scope="col">Result</th>
              <th scope="col">Why</th>
              <th scope="col">Ticket</th>
              <th scope="col" className="wsd-num">
                Runs
              </th>
              <th scope="col" className="wsd-num">
                Tokens
              </th>
              <th scope="col" className="wsd-num">
                Time
              </th>
            </tr>
          </thead>
          <tbody>
            {shown.map((night) => (
              <tr key={night.night}>
                <td data-label="Night" className="wsd-mono">
                  {night.night}
                </td>
                <td data-label="Result">
                  <CanaryOutcomeLabel night={night} />
                </td>
                <td data-label="Why" className="wsd-muted">
                  {night.cause ? <CanaryCause text={night.cause} className="canary-why" /> : "—"}
                </td>
                <td data-label="Ticket" className="wsd-mono">
                  <CanaryTicket night={night} />
                </td>
                <td data-label="Runs" className="wsd-num">
                  {night.runs}
                </td>
                <td data-label="Tokens" className="wsd-num">
                  {canaryTokens(night)}
                </td>
                <td data-label="Time" className="wsd-num">
                  {canaryWallTime(night)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {earlier > 0 ? (
        <Button variant="secondary" compact aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
          {showAll ? "Show the last week only" : `Show ${earlier} earlier nights`}
        </Button>
      ) : null}
    </>
  );

  return (
    <DashboardSection
      id="wsd-canary"
      title="Nightly canary"
      count={off ? "off" : nights.length > 0 ? `${passed} of ${nights.length} passed` : undefined}
      queries={[query]}
      errorTitle="Could not read the canary history"
      empty={nights.length === 0}
      emptyMessage={
        off ??
        `No canary has run here yet. Each night at ${canaryStartTime(history?.utc_hour ?? 7)} one small ticket runs ` +
          "through this workspace's whole workflow, so a broken stage shows up here before a real ticket meets it."
      }
      skeletonRows={3}
    >
      {off ? (
        <>
          <p className="wsd-section-empty">{off}</p>
          <details className="mq-landed">
            <summary>
              Past nights ({passed} of {nights.length} passed)
            </summary>
            {table}
          </details>
        </>
      ) : (
        table
      )}
    </DashboardSection>
  );
}
