import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";

import { api } from "../../api/client";
import type { ReviewCriterion } from "../../api/reviewApi";
import { ticketCriteriaKey } from "../../api/ticketCriteriaApi";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import "./TicketCriteria.css";

/** Stable across frames: the page, the chat's side card and its primitive share one read. */
export function useTicketCriteria(ticketId: string) {
  return useQuery({
    queryKey: ticketCriteriaKey(ticketId),
    queryFn: () => api.ticketCriteria(ticketId),
    enabled: Boolean(ticketId),
    refetchInterval: 15_000,
  });
}

const ANSWERED: ReadonlySet<ReviewCriterion["disposition"]> = new Set(["met", "delegated", "waived"]);

export function criteriaCounts(criteria: readonly ReviewCriterion[]) {
  const answered = criteria.filter((c) => ANSWERED.has(c.disposition));
  return {
    total: criteria.length,
    answered: answered.length,
    waived: criteria.filter((c) => c.disposition === "waived").length,
    yours: criteria.filter((c) => c.disposition === "person"),
    reworded: criteria.filter((c) => c.disposition === null && c.proven_wording),
    unproven: criteria.filter((c) => c.disposition === null && !c.proven_wording),
    answeredList: answered,
  };
}

const HOW: Record<"met" | "delegated" | "waived", string> = {
  met: "met",
  delegated: "handed on",
  waived: "waived",
};

/**
 * "Which of this ticket's criteria are still open, and which are mine?"
 *
 * One body for every frame it sits in: the ticket page's workflow column, the
 * chat's side card and the `ticket_criteria` primitive. A criterion with no
 * proof recorded is agent work still owed; one settled as a person's judgment
 * carries the question the gate will ask. Answered ones fold behind a count.
 */
export function TicketCriteriaList({ ticketId }: { ticketId: string }) {
  const read = useTicketCriteria(ticketId);
  const answeredId = useId();
  const [showAnswered, setShowAnswered] = useState(false);

  if (read.isPending) return <p className="ticket-criteria-note">Reading the criteria…</p>;
  if (read.isError) {
    return (
      <p className="ticket-criteria-warn" role="alert">
        {describeError(read.error, "the criteria did not load")}{" "}
        <Button variant="plain" className="ticket-criteria-link" onClick={() => void read.refetch()}>
          Retry
        </Button>
      </p>
    );
  }
  const criteria = read.data.criteria;
  if (!criteria.length) {
    return (
      <p className="ticket-criteria-note">
        No acceptance criteria written. Add them in Details, or ask Baxter to draft them.
      </p>
    );
  }
  const counts = criteriaCounts(criteria);
  return (
    <div className="ticket-criteria">
      <p className="ticket-criteria-summary">
        {counts.answered} of {counts.total} answered for
        {counts.waived ? ` · ${counts.waived} waived, delivered elsewhere` : ""}
        {counts.yours.length ? ` · ${counts.yours.length} for you to judge` : ""}
        {counts.reworded.length ? ` · ${counts.reworded.length} reworded since proven` : ""}
        {counts.unproven.length ? ` · ${counts.unproven.length} with no proof` : ""}
      </p>
      {counts.yours.length ? (
        <CriteriaGroup label="For you to judge" items={counts.yours.map((c) => ({ text: c.ask || c.text }))} />
      ) : null}
      {counts.reworded.length ? (
        <CriteriaGroup
          label="Reworded since proven"
          items={counts.reworded.map((c) => ({ text: c.text, note: `The proof was for: ${c.proven_wording}` }))}
        />
      ) : null}
      {counts.unproven.length ? (
        <CriteriaGroup label="No proof recorded" items={counts.unproven.map((c) => ({ text: c.text }))} />
      ) : null}
      {counts.answered ? (
        <>
          <Button
            variant="plain"
            className="ticket-criteria-link"
            aria-expanded={showAnswered}
            aria-controls={answeredId}
            onClick={() => setShowAnswered(!showAnswered)}
          >
            {showAnswered ? "Hide answered" : `Show ${counts.answered} answered`}
          </Button>
          {showAnswered ? (
            <ul id={answeredId} className="ticket-criteria-list">
              {counts.answeredList.map((c) => (
                <li key={c.text} title={c.reason || undefined}>
                  <span className="ticket-criteria-tag">{HOW[c.disposition as "met" | "delegated" | "waived"]}</span>
                  <span className="ticket-criteria-text">{c.text}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/** How many criteria a group shows before the rest fold behind "Show all". */
const SHOWN = 3;
/** Past about two lines at the column's width, a criterion is clamped and the group offers it whole. */
const LONG = 110;

/**
 * One group of criteria. Criteria run to a paragraph each, so a group shows
 * three, two lines apiece, and opens whole on request: the count says what
 * is owed, and the column stays readable beside a thread.
 */
function CriteriaGroup({ label, items }: { label: string; items: { text: string; note?: string }[] }) {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const texts = items.map((item) => item.text);
  const shown = open ? items : items.slice(0, SHOWN);
  return (
    <div className="ticket-criteria-group">
      <p className="ticket-criteria-label">
        {label} · {texts.length}
      </p>
      <ul id={listId} className="ticket-criteria-list">
        {shown.map(({ text, note }) => (
          <li key={text} className={note ? "ticket-criteria-item--noted" : undefined}>
            <span className={`ticket-criteria-text${open ? "" : " ticket-criteria-text--clamped"}`} title={open ? undefined : text}>
              {text}
            </span>
            {note ? <span className="ticket-criteria-earlier">{note}</span> : null}
          </li>
        ))}
      </ul>
      {texts.length > SHOWN || texts.some((text) => text.length > LONG) ? (
        <Button
          variant="plain"
          className="ticket-criteria-link"
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen(!open)}
        >
          {open ? "Show less" : texts.length > SHOWN ? `Show all ${texts.length}` : "Show in full"}
        </Button>
      ) : null}
    </div>
  );
}
