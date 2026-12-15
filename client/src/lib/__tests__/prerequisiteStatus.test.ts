/**
 * lg-carry-product-826: a prerequisite that holds the ticket never reads "met".
 *
 * `prerequisiteStatus` falls through to `{ text: "met", holding: false }` for
 * any reason it does not name, so widening `UnmetReason` on the server without
 * widening this reproduces the defect lg-milestone-that-770 fixed for
 * `not_landed`, one reason over: `TicketDependencies` and `TicketLinksCard`
 * tell the operator a holding prerequisite is met.
 *
 * `holdsDespiteState` is the second half: `blocked_on` judges prerequisites by
 * state, so a `done` one is met in `waiting_on` (its module docstring says so)
 * and on the 4 live rows `waiting_on` is empty. Two comparison sites for one
 * enum is what guarantees the lists diverge at the next reason, so both
 * `TicketAttention` and `TicketWaitingOn` read this one predicate.
 */
import type { TicketDependencyRef } from "../../api/types";
import * as statusModule from "../prerequisiteStatus";

const { prerequisiteStatus } = statusModule;

/**
 * The shared predicate criterion 12 asks for, read off the module rather than
 * imported by name: `implement` is the stage that adds it, and an unresolved
 * named import is a compile error rather than a failing test, so the suite
 * could not be red without this. The cast states the contract — one predicate
 * over one dependency row. A named import type-checks once it lands.
 */
function holdsDespiteState(dep: TicketDependencyRef): boolean {
  const predicate = (
    statusModule as unknown as {
      holdsDespiteState?: (row: TicketDependencyRef) => boolean;
    }
  ).holdsDespiteState;
  if (!predicate) throw new Error("prerequisiteStatus.holdsDespiteState is not exported yet");
  return predicate(dep);
}

function dep(overrides: Partial<TicketDependencyRef> = {}): TicketDependencyRef {
  return {
    id: "p1",
    external_id: "blob-sprite-studio-186",
    title: "Sprite studio",
    state: "done",
    work_item_type: "task",
    is_integration_review: false,
    workspace_slug: "blobert",
    unmet_reason: null,
    landing_target: "",
    overridden: false,
    ...overrides,
  };
}

const notOnBase = dep({
  unmet_reason: "not_on_base",
  landing_target: "blobert:main",
});

it("says a landed-but-unpublished prerequisite is holding, and names the base", () => {
  expect(prerequisiteStatus(notOnBase)).toEqual({
    text: "done, not published to blobert:main",
    holding: true,
  });
});

it("never lets an unpublished prerequisite fall through to the met default", () => {
  // The mutation: adding "not_on_base" to the type union and nothing else.
  // Every other assertion about the union still passes, and the operator is
  // told a prerequisite that is holding the ticket is met.
  expect(prerequisiteStatus(notOnBase).text).not.toBe("met");
  expect(prerequisiteStatus(notOnBase).holding).toBe(true);
});

it("does not reuse the not-landed wording, whose remedy is a different one", () => {
  const landed = prerequisiteStatus(dep({ unmet_reason: "not_landed", landing_target: "integration/x" }));
  expect(landed).toEqual({ text: "done, not landed on integration/x", holding: true });
  expect(prerequisiteStatus(notOnBase).text).not.toBe(landed.text);
});

it("keeps the met default for a prerequisite with no unmet reason", () => {
  expect(prerequisiteStatus(dep())).toEqual({ text: "met", holding: false });
  expect(prerequisiteStatus(dep({ unmet_reason: undefined }))).toEqual({
    text: "met",
    holding: false,
  });
});

it("reads a prerequisite a person started past as started past it, whatever the reason", () => {
  // Ordering: the override check precedes every reason, so a row the operator
  // already decided about does not come back as a hold.
  expect(prerequisiteStatus({ ...notOnBase, overridden: true })).toEqual({
    text: "started past it",
    holding: false,
  });
});

describe("holdsDespiteState", () => {
  it("names both reasons a state-judged list calls met", () => {
    expect(holdsDespiteState(notOnBase)).toBe(true);
    expect(holdsDespiteState(dep({ unmet_reason: "not_landed" }))).toBe(true);
  });

  it("does not name not_done, which every state-judged list already shows", () => {
    // Widening it to "any unmet reason" would make `TicketAttention`'s waiting
    // flag double-count what `waiting_on` already carries.
    expect(holdsDespiteState(dep({ unmet_reason: "not_done", state: "in_progress" }))).toBe(false);
  });

  it("is false for a met prerequisite and for one started past", () => {
    expect(holdsDespiteState(dep())).toBe(false);
    expect(holdsDespiteState(dep({ unmet_reason: undefined }))).toBe(false);
    expect(holdsDespiteState({ ...notOnBase, overridden: true })).toBe(false);
  });
});
