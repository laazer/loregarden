import type { ShipReason } from "../../api/types";
import { needsYouRows, type ShipRowInput } from "../homeNeedsYou";
import { needsMeReason, type ShipNeed } from "../workItemsTable";
import type { TicketTreeNode } from "../../api/types";

/**
 * The client half of criterion 9 (lg-carry-product-3563): every consumer that
 * branches on `ShipReason` decides the new member instead of falling through.
 *
 * The exhaustive `Record<>` sites fail at compile time and need no test. These
 * are the if-chains and the casts, which fail SILENTLY as green — including the
 * one that relabels a refusal `failing` on the home surface, which is the exact
 * false claim this ticket removes from the Checks column.
 *
 * Five of these sites were missed by the plan's census and found by grep.
 * `NEVER_STARTED` is a plain literal, narrowed from the stand-in double cast
 * once `ShipReason` gained the member.
 */
const NEVER_STARTED: ShipReason = "never_started";

function ship(overrides: Partial<ShipRowInput> = {}): ShipRowInput {
  return {
    ticket_id: "t1",
    external_id: "lg-carry-product-3563",
    title: "Carry a product",
    reason: NEVER_STARTED,
    pr_number: 86,
    check_names: ["Server", "Client"],
    carrying_branch: "publish/integration/lg-carry-product-817",
    ...overrides,
  } as ShipRowInput;
}

function shipRow(ships: ShipRowInput[]) {
  const rows = needsYouRows([], [], [], ships);
  const found = rows.find((row) => row.kind === "ship");
  if (!found) throw new Error("no ship row was produced");
  return found;
}

describe("homeNeedsYou on a refused ship", () => {
  it("does not relabel the group 'failing' (shipRows' reason cast)", () => {
    // `(reason === "pending" ? "pending" : "failing")` — the default arm is the
    // claim the operator reads, and it is the one this ticket calls false.
    const row = shipRow([ship(), ship({ ticket_id: "t2", external_id: "lg-carry-product-3564" })]);
    expect(row.title).not.toContain("failing");
    expect(row.where).not.toContain("failing");
  });

  it("does not print the raw enum value either", () => {
    const row = shipRow([ship()]);
    expect(`${row.title} ${row.where}`).not.toContain("never_started");
  });

  it("does not wear the 'yours to do' tone (shipChip's tail)", () => {
    // `return { tone: "you" }` is the tail arm: an account refusal is not the
    // operator's to fix by coding, and "you" is the home surface's word for that.
    const row = shipRow([ship()]);
    expect(row.chip.tone).not.toBe("bad");
    expect(row.chip.label).toBe("Ship");
  });

  it("still calls a real failing ship failing", () => {
    const row = shipRow([ship({ reason: "failing" }), ship({ ticket_id: "t2", reason: "failing" })]);
    expect(row.title).toContain("failing");
    expect(row.chip.tone).toBe("bad");
  });

  it("ranks a refusal without dropping it off the surface (SHIP_REASON_RANK)", () => {
    // A member missing from the rank Record reads as `undefined`, and
    // `undefined - 0` is NaN, which leaves the sort order unspecified.
    const rows = needsYouRows(
      [],
      [],
      [],
      [ship(), ship({ ticket_id: "t2", reason: "failing", pr_number: 99 })],
    );
    expect(rows.filter((row) => row.kind === "ship")).toHaveLength(2);
    expect(rows.map((row) => row.key)).toEqual([...new Set(rows.map((row) => row.key))]);
  });
});

describe("workItemsTable on a refused ship", () => {
  function node(): TicketTreeNode {
    return {
      id: "t1",
      external_id: "lg-carry-product-3563",
      title: "Carry a product",
      state: "done",
      children: [],
    } as unknown as TicketTreeNode;
  }

  function why(reason: ShipReason): string | null {
    const need: ShipNeed = { reason, pr_number: 86, pr_url: "https://github.com/o/r/pull/86" };
    return needsMeReason(node(), undefined, new Map([["t1", need]]));
  }

  it("does not put the raw enum value in the Why column (shipWhy's tail)", () => {
    // The tail is `PR #${n} ${reason}`, so today this reads "PR #86 never_started".
    expect(why(NEVER_STARTED)).not.toContain("never_started");
  });

  it("still says so, rather than dropping the row", () => {
    // A guard added as `if (reason === NEVER_STARTED) return null` would hide a
    // done ticket whose PR nothing verified. Deciding is not the same as hiding.
    expect(why(NEVER_STARTED)).not.toBeNull();
    expect(why(NEVER_STARTED)).toContain("86");
  });

  it("still names a real failure and a branch that never reached remote", () => {
    expect(why("failing")).toBe("PR #86 failing");
    expect(why("never_reached_remote")).toBe("Never reached remote");
  });
});
