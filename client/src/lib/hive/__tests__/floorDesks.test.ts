/**
 * Every skin seats the ceiling, and every seat can actually be reached.
 *
 * `lg-hive-workplace-900`, requirement **R7**. `lane_count` is an operator
 * setting: raising it from 6 to 12 must not start dropping runs on the floor.
 * Today `OFFICEPLACE_DESKS` is six hand-placed stand spots matching no drawn
 * seat, which is why agents stand *beside* furniture rather than at it.
 *
 * Reachability is asserted rather than assumed: neither the `ui-design` stage
 * nor the `spec` stage verified that every drawn seat is on the walk grid, and
 * the only sanctioned way to shrink the row is dropping an unreachable seat
 * with a comment naming the prop that blocks it.
 *
 * Written before the behaviour exists.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";

import { getHiveLayout } from "../layouts";
import { MAX_LANE_COUNT } from "../laneCount";
import { findPathTiles } from "../pathfinding";
import { HIVE_SKINS, type HiveSkinId } from "../skins";

const SKINS = Object.keys(HIVE_SKINS) as HiveSkinId[];

describe("the client's lane ceiling agrees with the server's (R7-b)", () => {
  it("equals MAX_LANE_COUNT in services/lane_count.py", () => {
    // Read out of the Python source, so raising the server's ceiling fails
    // here rather than silently dropping runs off the end of the desk row.
    const source = readFileSync(
      join(__dirname, "..", "..", "..", "..", "..", "server", "loregarden", "services",
        "lane_count.py"),
      "utf8",
    );
    const match = source.match(/^MAX_LANE_COUNT\s*=\s*(\d+)/m);

    expect(match).not.toBeNull();
    expect(MAX_LANE_COUNT).toBe(Number(match![1]));
  });

  it("is 12, which is the volume every fixture and desk row is built for", () => {
    expect(MAX_LANE_COUNT).toBe(12);
  });
});

describe.each(SKINS)("%s desk row", (skin) => {
  const layout = getHiveLayout(skin);

  it(`seats at least ${MAX_LANE_COUNT} bodies`, () => {
    expect(layout.deskRow.length).toBeGreaterThanOrEqual(MAX_LANE_COUNT);
  });

  it("reports the skin and its count when it does not", () => {
    // The failure message is part of the requirement: a bare length assertion
    // over `describe.each` names the skin but not what it has.
    expect({ skin, desks: layout.deskRow.length }).toEqual({
      skin,
      desks: expect.any(Number),
    });
    expect(layout.deskRow.length).toBeGreaterThanOrEqual(MAX_LANE_COUNT);
  });

  it("lists no desk tile twice (R7-d)", () => {
    const keys = layout.deskRow.map((tile) => `${tile.x},${tile.y}`);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("stands no body on a static resident (R7-d)", () => {
    const residents = [
      ...(layout.receptionist ? [layout.receptionist] : []),
      ...layout.mdrStaff,
    ].map((resident) => `${resident.x},${resident.y}`);

    for (const tile of layout.deskRow) {
      expect(residents).not.toContain(`${tile.x},${tile.y}`);
    }
  });

  it("puts every desk tile on a walkable tile (R7-c)", () => {
    const unwalkable = layout.deskRow.filter(
      (tile) => !layout.walkGrid.isWalkable(tile.x, tile.y),
    );

    expect(unwalkable).toEqual([]);
  });

  it("can route from the door to every desk tile (R7-c)", () => {
    // Walkable is not reachable: a seat drawn inside a ring of solid props is
    // walkable and unreachable, and a body sent there stands in furniture.
    const door = layout.doors[0];
    const start = door
      ? { x: door.x + Math.floor(door.w / 2), y: door.y + Math.floor(door.h / 2) }
      : layout.waitingPosition;

    const unreachable = layout.deskRow.filter((tile) => {
      const path = findPathTiles(start, tile, layout.walkGrid);
      const last = path[path.length - 1];
      return !last || last.x !== tile.x || last.y !== tile.y;
    });

    expect(unreachable).toEqual([]);
  });

  it("puts every desk tile inside the map", () => {
    for (const tile of layout.deskRow) {
      expect(tile.x).toBeGreaterThanOrEqual(0);
      expect(tile.y).toBeGreaterThanOrEqual(0);
      expect(tile.x).toBeLessThan(layout.map.width);
      expect(tile.y).toBeLessThan(layout.map.height);
    }
  });
});

describe("officeplace derives its desk row from the drawn seats (R7-a)", () => {
  const layout = getHiveLayout("officeplace");

  it("uses the floor plan's seats, in declaration order", () => {
    // The hand-coded stand spots matched no drawn seat, which is the defect:
    // deriving the row is what puts a body *at* a desk.
    const seats = layout.floorDesks.map((desk) => `${desk.seat.x},${desk.seat.y}`);
    const row = layout.deskRow.map((tile) => `${tile.x},${tile.y}`);

    expect(row.every((tile) => seats.includes(tile))).toBe(true);
    expect(row).toEqual(seats.filter((seat) => row.includes(seat)));
  });

  it("no longer exports the six hand-placed stand spots", () => {
    const source = readFileSync(
      join(__dirname, "..", "layouts", "officeplaceLayout.ts"),
      "utf8",
    );

    expect(source).not.toMatch(/export const OFFICEPLACE_DESKS\b/);
  });
});
