/**
 * The Floor at production's shape, and at the ceiling.
 *
 * `lg-hive-workplace-900`, requirement **R31**. A surface only ever seen on a
 * three-row fixture ships unusable, so this renders the real view over the real
 * API's response on the production-shaped scenario
 * (`server/tests/test_prod_shape_lanes.py` records it), at the two volumes that
 * matter: **0** runs — the common case, empty overnight — and **12**, which is
 * `MAX_LANE_COUNT`.
 *
 * Not 15. The description's "0–15" is distinct agents *per day* (14–21/day over
 * the week to 2026-11-27), not concurrency: 2 live, peak 8 over 30 days,
 * against `lane_count` 6.
 *
 * Written before the fixture is recorded.
 */

import type { ActiveRun } from "../../../lib/queueSocket";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import { characters, floor, queue, renderFloor, rows } from "./floorHarness";
import parallelStatus from "../../../test/fixtures/prod-shape/parallel-status.json";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));

const recorded = (parallelStatus as { active_runs: ActiveRun[] }).active_runs;

/** The fixture's own run shapes, fanned to `count` distinct entries. */
function fanned(count: number): ActiveRun[] {
  const workspaces = ["loregarden", "blobert", "lore-eden", "loremaker"];
  return Array.from({ length: count }, (_, n) => {
    const shape = recorded[n % recorded.length]!;
    return {
      ...shape,
      run_id: `${shape.run_id}-${n}`,
      ticket_id: `${shape.ticket_id}-${n}`,
      ticket_title: `${shape.ticket_title} (${n})`,
      workspace_name: workspaces[n % workspaces.length],
      workspace_slug: workspaces[n % workspaces.length],
      slot_number: n + 1,
    } as ActiveRun;
  });
}

describe("the recorded fixture is the production shape", () => {
  it("holds the two occupants the scenario builds", () => {
    expect(recorded).toHaveLength(2);
  });
});

describe("the Floor at 0 runs (R31-a)", () => {
  it("reports no usability problems", () => {
    queue({ activeRuns: [], loading: false, error: null });
    const { container } = renderFloor();

    expect(findUsabilityProblems(floor(container))).toEqual([]);
  });
});

describe("the Floor at 12 runs (R31-b, R31-c)", () => {
  it("reports no usability problems", () => {
    // The two it would catch here: 12 rows of five repeated fields is a table
    // pretending to be a list, and 12 rows with nothing to click is a dead end.
    queue({ activeRuns: fanned(12), loading: false, error: null });
    const { container } = renderFloor();

    expect(findUsabilityProblems(floor(container))).toEqual([]);
  });

  it("renders 12 rows and 12 characters", () => {
    queue({ activeRuns: fanned(12), loading: false, error: null });
    const { container } = renderFloor();

    expect(rows(container)).toHaveLength(12);
    expect(characters(container)).toHaveLength(12);
  });

  it("names at least three distinct workspaces across the rows", () => {
    // Four workspaces were active in the 7 days to 2026-11-27 (loregarden 223
    // / blobert 119 / lore-eden 116 / loremaker 99), and the pool is
    // machine-wide: a row that does not say whose work it is says nothing.
    queue({ activeRuns: fanned(12), loading: false, error: null });
    const { container } = renderFloor();

    const named = new Set(
      ["loregarden", "blobert", "lore-eden", "loremaker"].filter((workspace) =>
        rows(container).some((row) => (row.textContent ?? "").includes(workspace)),
      ),
    );

    expect(named.size).toBeGreaterThanOrEqual(3);
  });

  it("renders the fixture's own labels, not placeholders", () => {
    // A fixture whose labels never reach the row would let every assertion
    // above pass over twelve rows of em-dashes.
    queue({ activeRuns: fanned(12), loading: false, error: null });
    const { container } = renderFloor();

    const first = fanned(12)[0]!;
    expect(floor(container).textContent).toContain(first.ticket_title!);
    expect(floor(container).textContent).toContain(first.agent_name!);
  });
});
