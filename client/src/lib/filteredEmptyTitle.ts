import type { BlockedOn, TicketState, WorkItemType } from "../api/types";
import { TYPE_FILTERS } from "./ticketFilterOptions";
import { ticketStateLabel } from "./ticketStates";

const WAITING_ON: Record<BlockedOn, string> = {
  person: "you",
  tickets: "other tickets",
  agent: "an agent",
};

export interface WorkItemFilters {
  search: string;
  types: readonly WorkItemType[];
  states: readonly TicketState[];
  blockedOn: readonly BlockedOn[];
  /** Named when one workspace is picked, so it is seen to be part of the filter. */
  workspaceName: string | null;
}

/** Whether anything but the workspace is narrowing the list. */
export function hasWorkItemFilters({ search, types, states, blockedOn }: WorkItemFilters): boolean {
  return Boolean(search.trim()) || types.length + states.length + blockedOn.length > 0;
}

/** The sentence for a work-item list its filters emptied, naming the one to blame when there is one. */
export function filteredEmptyTitle(filters: WorkItemFilters): string {
  const { search, types, states, blockedOn, workspaceName } = filters;
  const where = workspaceName ? ` in ${workspaceName}` : "";
  const noun = types.length === 1 ? types[0] : "work item";
  const narrowed = Number(states.length > 0) + Number(blockedOn.length > 0);

  if (search.trim()) return `No ${noun}${where} matches “${search.trim()}”`;
  if (narrowed === 0 && types.length === 1) {
    const label = TYPE_FILTERS.find((type) => type.id === types[0])?.label ?? types[0];
    return `No ${label.toLowerCase()}${where}`;
  }
  if (narrowed === 1 && states.length === 1) return `No ${noun}${where} is ${ticketStateLabel(states[0]).toLowerCase()}`;
  if (narrowed === 1 && blockedOn.length === 1) return `No ${noun}${where} is waiting on ${WAITING_ON[blockedOn[0]]}`;
  return `No ${noun}${where} matches these filters`;
}
