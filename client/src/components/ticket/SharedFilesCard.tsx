import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../../api/client";
import type { TicketDetail } from "../../api/client";
import type {
  ClaimDropReason,
  PathClaimSource,
  SiblingClaim,
  SiblingClaimsView,
} from "../../api/ticketEdgeApi";
import { ticketPath } from "../../lib/appNavigation";
import { ticketStateChip } from "../../lib/ticketStates";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { StatusChip } from "../ui/StatusChip";

import "./TicketLinksCard.css";
import "./SharedFilesCard.css";

/** Said in words, from the sibling's side: what it has done to the file. */
const SOURCE_TEXT: Record<PathClaimSource, string> = {
  observed: "changed",
  declared: "about to change",
  planned: "planned",
};

/** Paths shown per sibling before "Show all": the largest live overlap shares 11. */
const PATHS_SHOWN = 4;

/**
 * Why the check could not answer, said from the operator's side. One sentence
 * per cause, because the result carries which one fired: a single "could not
 * check" tells a person nothing they could not have guessed.
 */
const CAUSE_TEXT: Record<ClaimDropReason, string> = {
  plan_names_no_files: "this ticket's plan names no file it will touch",
  plan_shape_unknown: "this ticket's plan lists its files in a shape the server does not know",
  plan_is_count_summary: "this ticket's plan counts its files rather than naming them",
  plan_entry_names_no_path: "every entry in this ticket's plan is prose rather than a path",
  plan_content_unreadable: "this ticket's newest plan could not be read",
  run_paths_unreadable: "a run's recorded changed files could not be read",
  sibling_enumeration_failed: "this ticket's landing tree could not be resolved",
};

/** The causes a 200 carried, in the order the vocabulary lists them. */
function describeCauses(drops: SiblingClaimsView["drops"]): string {
  const named = (Object.keys(CAUSE_TEXT) as ClaimDropReason[])
    .filter((reason) => (drops[reason] ?? 0) > 0)
    .map((reason) => CAUSE_TEXT[reason]);
  return named.length > 0 ? named.join("; ") : "the reason was not recorded";
}

export const siblingClaimsKey = (ticketId: string) => ["sibling-claims", ticketId] as const;

/**
 * "Which open sibling tickets will collide with this one, on which files, and
 * are they ordered?" — one row per sibling in the same landing tree that claims
 * a file this ticket claims. The name opens the sibling; "Wait for it" makes
 * this ticket wait until the sibling lands, so the two never edit side by side.
 */
export function SharedFilesCard({ ticket }: { ticket: TicketDetail }) {
  const headingId = useId();
  const claims = useQuery({
    queryKey: siblingClaimsKey(ticket.id),
    queryFn: () => api.siblingClaims(ticket.id),
    // The card renders its own failure, with a retry, where the answer would be.
    meta: { suppressErrorToast: true },
  });

  // Nothing while loading: one indexed read, well under the 200ms a skeleton is for.
  if (claims.isPending) return null;

  const unordered = claims.data?.siblings.filter((s) => !s.ordered).length ?? 0;

  return (
    <section className="tlk sfc" aria-labelledby={headingId}>
      <div className="tlk-head">
        <h2 id={headingId} className="tlk-title">
          Shared files
        </h2>
        {claims.data && claims.data.siblings.length > 0 ? (
          <span className="tlk-count">{claims.data.siblings.length}</span>
        ) : null}
        {unordered > 0 ? <span className="tlk-holding">{unordered} not ordered</span> : null}
      </div>
      {claims.isError ? (
        <div className="tlk-empty sfc-error" role="alert">
          {describeError(claims.error, "Could not check which siblings share this ticket's files")}.{" "}
          <Button variant="plain" className="tlk-more sfc-retry" onClick={() => void claims.refetch()}>
            Try again
          </Button>
        </div>
      ) : claims.data.outcome === "unavailable" ? (
        /* A typed unavailable is a successful 200 whose answer is unknown, so it
           is role="status" and not the error branch's role="alert" — and it is
           ahead of `claimed_paths === 0`, which it would otherwise fall through
           to and be read as "no collision". */
        <div className="tlk-empty sfc-unavailable bud" role="status">
          Could not check which siblings share this ticket&apos;s files:{" "}
          {describeCauses(claims.data.drops)}.{" "}
          {claims.data.drops.sibling_enumeration_failed && ticket.parent_ticket_id ? (
            <>
              <Link className="sfc-name" to={ticketPath(ticket.parent_ticket_id)}>
                Open the ticket it lands under
              </Link>
              .{" "}
            </>
          ) : null}
          <Button
            variant="plain"
            className="tlk-more sfc-retry"
            disabled={claims.isFetching}
            onClick={() => void claims.refetch()}
          >
            {claims.isFetching ? "Checking…" : "Try again"}
          </Button>
        </div>
      ) : claims.data.claimed_paths === 0 ? (
        <p className="tlk-empty">
          Claims no files yet. Once its plan names the files it will change, open siblings in the same tree that
          claim any of them are listed here.
        </p>
      ) : claims.data.siblings.length === 0 ? (
        <p className="tlk-empty">
          No open sibling claims any of the {claims.data.claimed_paths} files this ticket claims.
        </p>
      ) : (
        <ul className="tlk-list">
          {claims.data.siblings.map((sibling) => (
            <SiblingRow key={sibling.ticket_id} ticketId={ticket.id} sibling={sibling} />
          ))}
        </ul>
      )}
    </section>
  );
}

function SiblingRow({ ticketId, sibling }: { ticketId: string; sibling: SiblingClaim }) {
  const qc = useQueryClient();
  const [showAll, setShowAll] = useState(false);
  const chip = ticketStateChip(sibling.state);
  const wait = useMutation({
    meta: { errorTitle: `Wait for ${sibling.external_id}` },
    mutationFn: () => api.addDependency(ticketId, sibling.ticket_id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: siblingClaimsKey(ticketId) });
      void qc.invalidateQueries({ queryKey: ["ticket", ticketId] });
      void qc.invalidateQueries({ queryKey: ["ticket-tree"] });
    },
  });
  const paths = showAll ? sibling.paths : sibling.paths.slice(0, PATHS_SHOWN);

  return (
    <li className="sfc-item">
      <div className="sfc-top">
        <Link className="sfc-name" to={ticketPath(sibling.ticket_id)}>
          {sibling.title}
        </Link>
        <StatusChip tone={chip.tone} label={chip.label} />
      </div>
      <div className="sfc-meta">
        <span className="tlk-id" title={sibling.external_id}>
          {sibling.external_id}
        </span>
        {sibling.ordered ? (
          <span className="sfc-ordered">Ordered</span>
        ) : (
          <Button
            variant="secondary"
            compact
            disabled={wait.isPending}
            aria-label={`Wait for ${sibling.external_id} to land before this ticket runs`}
            onClick={() => wait.mutate()}
          >
            {wait.isPending ? "Linking…" : "Wait for it"}
          </Button>
        )}
      </div>
      <ul className="sfc-paths" aria-label={`Files shared with ${sibling.external_id}`}>
        {paths.map((claim) => (
          <li key={claim.path} className="sfc-path">
            <span className="sfc-path-name" title={claim.path}>
              {claim.path}
            </span>
            <span className={`sfc-source sfc-source--${claim.source}`}>{SOURCE_TEXT[claim.source]}</span>
          </li>
        ))}
      </ul>
      {sibling.paths.length > PATHS_SHOWN ? (
        <Button variant="plain" className="tlk-more" aria-expanded={showAll} onClick={() => setShowAll((v) => !v)}>
          {showAll ? "Show fewer" : `Show all ${sibling.paths.length} files`}
        </Button>
      ) : null}
    </li>
  );
}
