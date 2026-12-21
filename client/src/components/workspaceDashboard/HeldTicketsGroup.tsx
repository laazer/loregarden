import { useState } from "react";

import type { TicketSummary } from "../../api/types";
import { groupByRootBlocker } from "../../lib/workspaceDashboard";
import { FoldToggle } from "./FoldToggle";
import { WaitingOnLinks } from "../waiting/WaitingOnLinks";

/** Roots listed before the rest fold away: the ones needing a person sort into them. */
const SHOWN = 4;

/**
 * Tickets waiting on other tickets, by what they wait on first.
 *
 * Not yours to unblock, so not counted as waiting on you: the operator's
 * question is "which ticket, if it moved, would free the most?" — and whether
 * that one needs them. 322 tickets wait on a prerequisite on the live board
 * (2026-10-20); listing them would bury the section, so each row is one root
 * with how many it holds, a root needing a person first.
 */
export function HeldTicketsGroup({ held, workspaceSlug }: { held: TicketSummary[]; workspaceSlug: string }) {
  const [expanded, setExpanded] = useState(false);
  const groups = groupByRootBlocker(held);
  if (groups.length === 0) return null;
  const visible = expanded ? groups : groups.slice(0, SHOWN);

  return (
    <div className="wsd-group">
      <h3 className="wsd-group-title">
        Waiting on other tickets · {held.length} held by {groups.length}
      </h3>
      <ul className="wsd-rows">
        {visible.map(({ root, held: holding }) => (
          <li key={root.id} className="wsd-row wsd-row--stack">
            <span className="wsd-row-title">{root.title}</span>
            <span className="wsd-held-line">
              <WaitingOnLinks refs={[root]} here={workspaceSlug} />
              <span>holds {holding.length}:</span>
              <WaitingOnLinks
                refs={holding.map((ticket) => ({
                  id: ticket.id,
                  external_id: ticket.external_id,
                  title: ticket.title,
                  state: ticket.state,
                  reason: "prerequisite",
                  blocked_on: null,
                  workspace_slug: ticket.workspace_slug,
                }))}
                here={workspaceSlug}
                shown={2}
              />
            </span>
          </li>
        ))}
      </ul>
      <FoldToggle total={groups.length} limit={SHOWN} expanded={expanded} onToggle={() => setExpanded((open) => !open)} />
    </div>
  );
}
