/**
 * Creating a container the batch is missing, from inside the confirm step.
 *
 * Pure functions over the draft array: the modal owns the state and these own
 * the rule for what a new milestone, capability or feature looks like and what
 * it is attached to. Extracted so the confirm modal stays about the batch.
 */

import type { TicketImportItem, TicketSummary } from "../api/client";
import {
  applyMilestoneToTicket,
  applyParentToTicket,
  buildImportMilestoneOptions,
  buildQuickImportItem,
  collectImportExternalIds,
  milestoneOptionFromItem,
} from "./importTicketPreview";

/** The appended item, and the drafts with it attached where it was asked for. */
export interface QuickCreateOutcome {
  drafts: TicketImportItem[];
  created: TicketImportItem;
}

function attachAsParent(
  drafts: TicketImportItem[],
  created: TicketImportItem,
  ticketIndex: number,
): TicketImportItem[] {
  return drafts.map((ticket, index) =>
    index === ticketIndex
      ? applyParentToTicket(ticket, {
          id: null,
          external_id: created.external_id ?? "",
          label: `${created.external_id} · ${created.title} (new)`,
          source: "quick",
        })
      : ticket,
  );
}

export function quickCreateMilestone(
  drafts: TicketImportItem[],
  title: string,
  workspaceTickets: TicketSummary[],
  ticketIndex: number | undefined,
): QuickCreateOutcome {
  const created = buildQuickImportItem({
    work_item_type: "milestone",
    title,
    existingExternalIds: collectImportExternalIds(workspaceTickets, drafts),
  });
  const next = [...drafts, created];
  if (ticketIndex === undefined) return { drafts: next, created };
  const milestone = milestoneOptionFromItem(created);
  return {
    drafts: next.map((ticket, index) =>
      index === ticketIndex ? applyMilestoneToTicket(ticket, milestone) : ticket,
    ),
    created,
  };
}

export function quickCreateCapability(
  drafts: TicketImportItem[],
  title: string,
  featureKey: string,
  workspaceTickets: TicketSummary[],
  ticketIndex: number,
): TicketImportItem[] {
  let parent_ticket_id: string | null = null;
  let parent_external_id = "";
  if (featureKey.startsWith("id:")) {
    parent_ticket_id = featureKey.slice(3);
  } else if (featureKey.startsWith("ext:")) {
    parent_external_id = featureKey.slice(4);
  } else {
    // silent-ok: a key in neither spelling names no feature, so there is
    // nothing to create under; the Add control stays disabled until one is
    // chosen, which is where the operator is told.
    return drafts;
  }

  const featureTicket =
    workspaceTickets.find(
      (ticket) => ticket.work_item_type === "feature" && ticket.id === parent_ticket_id,
    ) ??
    drafts.find(
      (ticket) => ticket.work_item_type === "feature" && ticket.external_id === parent_external_id,
    );

  const created = buildQuickImportItem({
    work_item_type: "capability",
    title,
    existingExternalIds: collectImportExternalIds(workspaceTickets, drafts),
    parent_ticket_id,
    parent_external_id,
    milestone: featureTicket?.milestone ?? "",
  });
  return attachAsParent([...drafts, created], created, ticketIndex);
}

export function quickCreateFeature(
  drafts: TicketImportItem[],
  title: string,
  milestoneKey: string,
  workspaceTickets: TicketSummary[],
  ticketIndex: number,
): TicketImportItem[] {
  const milestone = buildImportMilestoneOptions(workspaceTickets, drafts).find(
    (option) => option.external_id === milestoneKey,
  );
  // silent-ok: as above — a key naming no milestone leaves the batch untouched,
  // and the control that sent it is disabled until one is selected.
  if (!milestone) return drafts;

  const created = buildQuickImportItem({
    work_item_type: "feature",
    title,
    existingExternalIds: collectImportExternalIds(workspaceTickets, drafts),
    parent_ticket_id: milestone.id,
    parent_external_id: milestone.id ? "" : milestone.external_id,
    milestone: milestone.milestone,
  });
  return attachAsParent([...drafts, created], created, ticketIndex);
}
