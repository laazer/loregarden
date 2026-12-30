import { useMemo, useState } from "react";

import type { NodeStatus, PlanNode } from "../../../api/initiativeApi";
import type { TicketSummary } from "../../../api/types";
import { ticketStateLabel } from "../../../lib/ticketStates";
import { peekTicket } from "../../../state/ticketPeekStore";
import { Button } from "../../ui/Button";
import { NothingYet } from "../../garden/GardenState";

/** Children drawn per level before "Show all", as the board caps its columns: a phase can hold eighty tickets. */
const SHOWN = 12;

/** What the plan's graph adds to a ticket's state, when it says something the state does not. */
const NODE_HINT: Partial<Record<NodeStatus, string>> = {
  ready: "ready to start",
  waiting: "waiting on prerequisites",
  needs_person: "for a person",
};

interface TreeContext {
  childrenOf: Map<string, TicketSummary[]>;
  nodeById: Map<string, PlanNode>;
}

/** Done and won't-do: closed, drawn muted and below the open work. */
function isResolved(ticket: TicketSummary): boolean {
  return ticket.state === "done" || ticket.state === "wont_do";
}

/** Open work first, resolved last; each group keeps its order, so the cap cuts closed tickets before open ones. */
function openFirst(items: TicketSummary[]): TicketSummary[] {
  return [...items.filter((t) => !isResolved(t)), ...items.filter(isResolved)];
}

function Branch({ items, ctx, above }: { items: TicketSummary[]; ctx: TreeContext; above: ReadonlySet<string> }) {
  const [all, setAll] = useState(false);
  const ordered = useMemo(() => openFirst(items), [items]);
  const shown = all ? ordered : ordered.slice(0, SHOWN);
  return (
    <>
      {shown.map((ticket) => (
        <TreeItem key={ticket.id} ticket={ticket} ctx={ctx} above={above} />
      ))}
      {items.length > shown.length ? (
        <li>
          <Button variant="plain" className="plan-inline-btn" onClick={() => setAll(true)}>
            Show all {items.length}
          </Button>
        </li>
      ) : null}
    </>
  );
}

function TreeItem({ ticket, ctx, above }: { ticket: TicketSummary; ctx: TreeContext; above: ReadonlySet<string> }) {
  const [open, setOpen] = useState(false);
  // A parent loop would otherwise unfold forever.
  const kids = (ctx.childrenOf.get(ticket.id) ?? []).filter((kid) => !above.has(kid.id));
  const hint = NODE_HINT[ctx.nodeById.get(ticket.id)?.status ?? "done"];
  const resolved = isResolved(ticket);
  const listId = `plan-tree-${ticket.id}`;
  return (
    <li className={resolved ? "plan-row-done" : undefined}>
      <div className="plan-tree-item">
        {kids.length > 0 ? (
          <Button
            variant="plain"
            className="plan-icon-btn plan-tree-toggle"
            aria-expanded={open}
            aria-controls={listId}
            aria-label={`${open ? "Hide" : "Show"} the ${kids.length} under ${ticket.external_id}`}
            onClick={() => setOpen((value) => !value)}
          >
            {open ? "▾" : "▸"}
          </Button>
        ) : (
          <span className="plan-tree-spacer" aria-hidden />
        )}
        <Button
          variant="plain"
          className="plan-link"
          title={`Open ${ticket.external_id}`}
          onClick={() => peekTicket(ticket.id)}
        >
          <span className="plan-mono">{ticket.external_id}</span> {ticket.title}
        </Button>
        <span className="plan-muted plan-tree-meta">
          {ticket.work_item_type} · {ticketStateLabel(ticket.state)}
          {hint && !resolved ? ` · ${hint}` : ""}
          {kids.length > 0 ? ` · ${kids.length} under it` : ""}
        </span>
      </div>
      {open && kids.length > 0 ? (
        <ul className="plan-tree" id={listId}>
          <Branch items={kids} ctx={ctx} above={new Set(above).add(ticket.id)} />
        </ul>
      ) : null}
    </li>
  );
}

/**
 * The work under one phase, as the tree it is: features under a milestone,
 * tasks under a feature. Each level opens on demand, so a phase of eighty
 * tickets reads as its handful of features first.
 */
export function PhaseTree({
  root,
  childrenOf,
  nodeById,
  id,
}: {
  root: { id: string; external_id: string };
  childrenOf: Map<string, TicketSummary[]>;
  nodeById: Map<string, PlanNode>;
  id: string;
}) {
  const kids = childrenOf.get(root.id) ?? [];
  if (kids.length === 0) {
    return (
      <div id={id}>
        <NothingYet line title={`Nothing under ${root.external_id} yet`} action={null} />
      </div>
    );
  }
  return (
    <ul className="plan-tree plan-tree-root" id={id} aria-label={`Work under ${root.external_id}`}>
      <Branch items={kids} ctx={{ childrenOf, nodeById }} above={new Set([root.id])} />
    </ul>
  );
}
