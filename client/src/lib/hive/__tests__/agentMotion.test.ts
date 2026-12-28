import {
  ERRAND_PAUSE_MS,
  IDLE_BEFORE_ERRAND_MS,
  poseAt,
  retarget,
  stableErrandIndex,
  type AgentSegment,
} from "../agentMotion";
import type { HiveOfficeErrand } from "../layouts/officeplaceLayout";
import { HIVE_WALK_TILES_PER_S } from "../speed";
import { createOpenWalkGrid, type WalkGrid } from "../pathfinding";

function openGrid(width = 12, height = 12): WalkGrid {
  return createOpenWalkGrid(width, height);
}

describe("agentMotion (R2, AC2)", () => {
  it("exports the canonical motion constants", () => {
    // `TILE_SPEED` collapsed into the one walk-speed binding in lg-hive-office-2783
    // (criterion 9): this module is dormant but kept for lg-hive-office-3540, so it
    // must read the constant it will be wired back in with.
    expect(HIVE_WALK_TILES_PER_S).toBe(4.5);
    expect(IDLE_BEFORE_ERRAND_MS).toBe(4500);
    expect(ERRAND_PAUSE_MS).toBe(3000);
  });

  it("places a walking agent at HIVE_WALK_TILES_PER_S * t tiles along the path and stops at target", () => {
    const grid = openGrid();
    const desk = { x: 1, y: 1 };
    const target = { x: 10, y: 1 };
    const seg: AgentSegment = retarget(null, target, 0, grid, desk);

    // After 1000ms at 4.5 tiles/s, the agent has travelled 4.5 tiles from x=1 -> x=5.5.
    const mid = poseAt(seg, [], desk, "working", 1000, "agent-1", grid);
    expect(mid.walking).toBe(true);
    expect(mid.walkElapsedMs).toBeCloseTo(1000, 3);
    expect(mid.tile.x).toBeCloseTo(5.5, 2);
    expect(mid.tile.y).toBeCloseTo(1, 2);
    expect(mid.errandLabel).toBeNull();

    // After 5000ms (22.5 tiles > 9 tiles), the agent has arrived at target.
    const done = poseAt(seg, [], desk, "working", 5000, "agent-1", grid);
    expect(done.walking).toBe(false);
    expect(done.tile).toEqual(target);
  });

  it("continues from the current interpolated position on mid-walk retarget (no jump)", () => {
    const grid = openGrid();
    const desk = { x: 1, y: 1 };
    const firstTarget = { x: 10, y: 1 };
    const secondTarget = { x: 10, y: 8 };

    const seg1 = retarget(null, firstTarget, 0, grid, desk);
    const before = poseAt(seg1, [], desk, "working", 1000, "agent-1", grid);

    const seg2 = retarget(seg1, secondTarget, 1000, grid, desk);
    const rightAfter = poseAt(seg2, [], desk, "working", 1000, "agent-1", grid);

    expect(rightAfter.tile.x).toBeCloseTo(before.tile.x, 3);
    expect(rightAfter.tile.y).toBeCloseTo(before.tile.y, 3);
  });

  it("computes deterministic closed-form errand cycles when idle at desk", () => {
    const grid = openGrid();
    const desk = { x: 1, y: 1 };
    const errands: HiveOfficeErrand[] = [
      {
        id: "coffee",
        label: "Coffee run",
        stand: { x: 5, y: 1 },
        object: { id: "coffee-machine", label: "Coffee machine", tile: { x: 5, y: 0 } },
      },
      {
        id: "printer",
        label: "Printer",
        stand: { x: 1, y: 5 },
        object: { id: "printer", label: "Printer", tile: { x: 0, y: 5 } },
      },
    ];
    const seg = retarget(null, desk, 0, grid, desk);

    // Before IDLE_BEFORE_ERRAND_MS: still at desk, not walking, no errand label.
    const idlePose = poseAt(seg, errands, desk, "idle", IDLE_BEFORE_ERRAND_MS - 100, "agent-1", grid);
    expect(idlePose.walking).toBe(false);
    expect(idlePose.tile).toEqual(desk);
    expect(idlePose.errandLabel).toBeNull();

    // During walk to errand spot (4 tiles at 4.5 tiles/s = ~889ms): walking with spot label.
    const expectedIdx = stableErrandIndex("agent-1", errands.length, 1);
    const expectedSpot = errands[expectedIdx]!;
    const walkingTo = poseAt(
      seg,
      errands,
      desk,
      "idle",
      IDLE_BEFORE_ERRAND_MS + 400,
      "agent-1",
      grid,
    );
    expect(walkingTo.walking).toBe(true);
    expect(walkingTo.errandLabel).toBe(expectedSpot.label);

    // Determinism: same inputs produce identical pose.
    const walkingToAgain = poseAt(
      seg,
      errands,
      desk,
      "idle",
      IDLE_BEFORE_ERRAND_MS + 400,
      "agent-1",
      grid,
    );
    expect(walkingToAgain).toEqual(walkingTo);
  });

  // Break-pass: negative elapsed time (sceneNow < t0Scene) must clamp to segment.from.
  it("clamps to segment start when sceneNow precedes t0Scene", () => {
    const grid = openGrid();
    const desk = { x: 2, y: 2 };
    const target = { x: 8, y: 2 };
    const seg = retarget(null, target, 5000, grid, desk);
    const pose = poseAt(seg, [], desk, "working", 4000, "agent-1", grid);
    expect(pose.tile).toEqual(desk);
    expect(pose.walkElapsedMs).toBe(0);
  });
});
