import type { TicketDependencyRef } from "../api/types";
import { ticketStateLabel } from "./ticketStates";

/**
 * The reasons a prerequisite holds this ticket that every state-judged list
 * calls met.
 *
 * `blocked_on` judges prerequisites by state — its own module docstring says a
 * done-but-unlanded one reads as met there — so `ticket.waiting_on` is empty on
 * exactly the rows these reasons exist for. A surface that compares against a
 * literal instead of this predicate diverges from its sibling at the next
 * reason, which is how `not_landed` and `not_on_base` came to be rendered by
 * two different rules.
 */
export function holdsDespiteState(dep: TicketDependencyRef): boolean {
  if (dep.overridden) return false;
  return dep.unmet_reason === "not_landed" || dep.unmet_reason === "not_on_base";
}

/** Where a prerequisite stands, as dispatch judges it: whether it still holds this ticket, and why. */
export function prerequisiteStatus(dep: TicketDependencyRef): { text: string; holding: boolean } {
  if (dep.overridden) return { text: "started past it", holding: false };
  if (dep.unmet_reason === "not_landed") {
    return { text: `done, not landed on ${dep.landing_target || "the target"}`, holding: true };
  }
  if (dep.unmet_reason === "not_on_base") {
    // Landed on its own tree's branch, which the base does not hold yet: its
    // output is not consumable from here, whatever its ticket says. Falling
    // through to "met" is the defect lg-milestone-that-770 fixed for
    // `not_landed`, one reason over.
    return { text: `done, not published to ${dep.landing_target || "the base"}`, holding: true };
  }
  if (dep.unmet_reason === "not_done") {
    return { text: `waiting · ${ticketStateLabel(dep.state).toLowerCase()}`, holding: true };
  }
  return { text: "met", holding: false };
}
