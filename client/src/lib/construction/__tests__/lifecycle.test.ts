// R2 — lifecycle is derived from ticket state and stage progress in ONE
// function, and the four values are the whole enum.
import {
  IMPLEMENT_STAGE_KEY,
  LIFECYCLE_FILL_OPACITY,
  LIFECYCLE_ORDER,
  LIFECYCLE_STATE_FLOOR,
  OUTLINE_OPACITY,
  buildConstructionGrammar,
  derivePieceLifecycle,
} from "../index";
import { ALL_PENDING, IMPLEMENT_DONE, IMPLEMENT_RUNNING, piece } from "./pieceFactory";
import type { TicketState } from "../../../api/types";

describe("derivePieceLifecycle — one value per state (AC-4, AC-R2.1)", () => {
  it("is planned for a backlog piece whose every stage is pending", () => {
    expect(derivePieceLifecycle(piece({ state: "backlog", stages: ALL_PENDING }))).toBe("planned");
  });

  it("is started for a backlog piece with one stage running", () => {
    expect(derivePieceLifecycle(piece({ state: "backlog", stages: IMPLEMENT_RUNNING }))).toBe(
      "started",
    );
  });

  it("is implemented when the implement stage is done but it has not landed on base", () => {
    expect(
      derivePieceLifecycle(
        piece({ state: "in_progress", stages: IMPLEMENT_DONE, delivery: "landed_not_on_base" }),
      ),
    ).toBe("implemented");
  });

  it("is validated only when it landed on base", () => {
    expect(
      derivePieceLifecycle(
        piece({ state: "done", stages: IMPLEMENT_DONE, delivery: "on_base" }),
      ),
    ).toBe("validated");
  });

  // AC-R2.2. Reading `validated` from `state === "done"` would report 48 of the
  // largest subtree's pieces as landed when they are not.
  it("does not read validated from state done (the 48-piece mis-report)", () => {
    expect(
      derivePieceLifecycle(
        piece({ state: "done", stages: IMPLEMENT_DONE, delivery: "landed_not_on_base" }),
      ),
    ).toBe("implemented");
  });

  // BREAK: `delivery === "on_base"` is the only road to validated. A mutant
  // reading `delivery !== "not_landed"` would pass the two tests above.
  it("is not validated for delivery not_landed or null", () => {
    for (const delivery of ["not_landed", null] as const) {
      expect(derivePieceLifecycle(piece({ state: "done", stages: IMPLEMENT_DONE, delivery }))).toBe(
        "implemented",
      );
    }
  });

  // AC-R2.3 — the reopened case. Without the state floor this has no single
  // right answer, and a stage-progress-only reading reports `planned`.
  it("is started for a ticket that ran and was reopened with every stage reset", () => {
    expect(
      derivePieceLifecycle(
        piece({ state: "in_progress", stages: ALL_PENDING, delivery: null }),
      ),
    ).toBe("started");
  });

  // AC-R2.4 — an empty stage list must not make a done ticket look planned.
  it("is implemented for state done with no stages at all", () => {
    expect(derivePieceLifecycle(piece({ state: "done", stages: [], delivery: null }))).toBe(
      "implemented",
    );
  });

  // BREAK: a mutant that takes the stage-progress reading alone, or the floor
  // alone, passes several tests above. These two pin "the LATER of the two".
  it("takes the later of stage progress and the state floor, in both directions", () => {
    // Stage progress is ahead of the floor (backlog floors to planned).
    expect(
      derivePieceLifecycle(
        piece({ state: "backlog", stages: IMPLEMENT_DONE, delivery: "landed_not_on_base" }),
      ),
    ).toBe("implemented");
    // The floor is ahead of stage progress (every stage pending).
    expect(derivePieceLifecycle(piece({ state: "done", stages: ALL_PENDING }))).toBe("implemented");
  });

  // BREAK: "a run has begun" is ANY status other than pending, not just
  // "running". A mutant checking `=== "running"` passes the started test above.
  it.each(["awaiting", "blocked", "done", "wont_do"] as const)(
    "reads a stage status of %s as a begun run",
    (status) => {
      expect(
        derivePieceLifecycle(piece({ state: "backlog", stages: [{ key: "plan", status }] })),
      ).toBe("started");
    },
  );

  // AC-R2.7 — the stage key is a per-workspace database row, not a constant of
  // the universe. The documented fallback is a key CONTAINING "implement".
  it("reaches implemented through a differently-named implement stage", () => {
    expect(
      derivePieceLifecycle(
        piece({
          state: "in_progress",
          stages: [{ key: "implement-frontend", status: "done" }],
          delivery: "landed_not_on_base",
        }),
      ),
    ).toBe("implemented");
  });

  it("stays planned when no stage is implement-shaped and nothing has begun", () => {
    expect(
      derivePieceLifecycle(
        piece({
          state: "backlog",
          stages: [
            { key: "plan", status: "pending" },
            { key: "spec", status: "pending" },
          ],
        }),
      ),
    ).toBe("planned");
  });

  // BREAK: a mutant reading "any stage done -> implemented" would pass the
  // tests above. A done stage that is not the implement stage is only `started`.
  it("does not read a done plan stage as implemented", () => {
    expect(
      derivePieceLifecycle(
        piece({
          state: "backlog",
          stages: [
            { key: "plan", status: "done" },
            { key: "spec", status: "running" },
          ],
        }),
      ),
    ).toBe("started");
  });

  it("names its implement stage key", () => {
    expect(IMPLEMENT_STAGE_KEY).toBe("implement");
  });

  // Determinism: same input, same answer, and no reliance on call order.
  it("is referentially transparent", () => {
    const p = piece({ state: "in_progress", stages: IMPLEMENT_RUNNING });
    expect(derivePieceLifecycle(p)).toBe(derivePieceLifecycle(p));
  });
});

describe("the four values are the whole enum (AC-R5.4)", () => {
  it("has exactly four lifecycle values in ascending order", () => {
    expect(LIFECYCLE_ORDER).toEqual(["planned", "started", "implemented", "validated"]);
    expect(LIFECYCLE_ORDER).toHaveLength(4);
    expect(Object.isFrozen(LIFECYCLE_ORDER)).toBe(true);
  });

  it("has no lifecycle slot for wont_do or blocked", () => {
    expect(LIFECYCLE_ORDER).not.toContain("wont_do");
    expect(LIFECYCLE_ORDER).not.toContain("blocked");
  });

  // BREAK: the floor map is where a wrong reading hides. A mutant flooring
  // `done -> validated` or `blocked -> started` passes every test that only
  // exercises derivePieceLifecycle through stage progress.
  it("floors every ticket state at a named lifecycle, and never at validated", () => {
    const states: TicketState[] = ["backlog", "in_progress", "blocked", "parked", "done", "wont_do"];
    expect(Object.keys(LIFECYCLE_STATE_FLOOR).sort()).toEqual([...states].sort());
    expect(LIFECYCLE_STATE_FLOOR).toEqual({
      backlog: "planned",
      in_progress: "started",
      blocked: "planned",
      parked: "planned",
      done: "implemented",
      wont_do: "planned",
    });
    expect(Object.isFrozen(LIFECYCLE_STATE_FLOOR)).toBe(true);
    expect(Object.values(LIFECYCLE_STATE_FLOOR)).not.toContain("validated");
  });

  // AC-R2.5 — the flag does not consume a lifecycle slot.
  it("reports lifecycle implemented AND abandoned for an abandoned piece that was built", () => {
    const result = buildConstructionGrammar({
      pieces: [
        piece({
          pieceKey: "a",
          state: "wont_do",
          stages: IMPLEMENT_DONE,
          delivery: "landed_not_on_base",
        }),
      ],
      rootKey: "a",
    });
    const only = result.pieces[0];
    expect(only.lifecycle).toBe("implemented");
    expect(only.abandoned).toBe(true);
  });
});

describe("opacity values (AC-9, AC-R2.6)", () => {
  it("is exactly planned 0.45, started 0.65, implemented 0.85, validated 1.0", () => {
    expect(LIFECYCLE_FILL_OPACITY).toEqual({
      planned: 0.45,
      started: 0.65,
      implemented: 0.85,
      validated: 1.0,
    });
  });

  // BREAK: `Object.isFrozen(undefined)` is true, so a frozen-ness assertion on
  // its own passes against a map that does not exist. Pin that it is an object
  // with exactly the four keys first.
  it("is frozen, so no consumer can retune the scale at runtime", () => {
    expect(typeof LIFECYCLE_FILL_OPACITY).toBe("object");
    expect(Object.keys(LIFECYCLE_FILL_OPACITY).sort()).toEqual([...LIFECYCLE_ORDER].sort());
    expect(Object.isFrozen(LIFECYCLE_FILL_OPACITY)).toBe(true);
  });

  // BREAK: a mutant that swaps two values, or dims a planned piece to a ghost,
  // passes a test that only checks "four numbers between 0 and 1".
  it("never goes below 0.45 and rises strictly with lifecycle", () => {
    const values = LIFECYCLE_ORDER.map((value) => LIFECYCLE_FILL_OPACITY[value]);
    expect(Math.min(...values)).toBeGreaterThanOrEqual(0.45);
    for (let i = 1; i < values.length; i += 1) {
      expect(values[i]).toBeGreaterThan(values[i - 1]);
    }
  });

  it("holds the outline stroke at full opacity", () => {
    expect(OUTLINE_OPACITY).toBe(1);
  });
});
