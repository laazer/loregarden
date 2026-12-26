/**
 * The layout catalogue: where every skin's rooms, desks and walk grid come from.
 *
 * Split out of `layouts/index.ts`, which is a barrel and is held to one
 * (`ts-organization`): the definitions are the substance and the barrel is the
 * door.
 */

import { MAX_LANE_COUNT } from "../laneCount";
import type { WalkGrid } from "../pathfinding";
import { createOpenWalkGrid } from "../pathfinding";
import type { HiveSkinId, HiveStationId } from "../skins";
import {
  OFFICEPLACE_DESK_ROW,
  OFFICEPLACE_DOORS,
  OFFICEPLACE_ERRANDS,
  OFFICEPLACE_FLOOR_DESKS,
  OFFICEPLACE_MAP,
  OFFICEPLACE_MDR_STAFF,
  OFFICEPLACE_PROPS,
  OFFICEPLACE_RECEPTIONIST,
  OFFICEPLACE_ROOMS,
  OFFICEPLACE_STATIONS,
  OFFICEPLACE_WAITING,
  OFFICEPLACE_ZONES,
  type FloorDesk,
  type FloorDoor,
  type FloorProp,
  type FloorRoom,
  type HiveLayoutZone,
  type HiveOfficeErrand,
  type HiveOfficeReceptionist,
  type HiveOfficeResident,
} from "./officeplaceLayout";
import { createOfficeplaceOpenWalkGrid } from "./walkGrid";

export interface HiveLayout {
  map: { tileSize: number; width: number; height: number };
  stationPositions: Record<HiveStationId, { x: number; y: number }>;
  waitingPosition: { x: number; y: number };
  deskRow: readonly { x: number; y: number }[];
  scenery?: string;
  zones: HiveLayoutZone[];
  errands: HiveOfficeErrand[];
  receptionist: HiveOfficeReceptionist | null;
  /** Static placeholder NPCs pinned to a room (e.g. MDR QA staff). */
  mdrStaff: HiveOfficeResident[];
  hideStationSprites: boolean;
  walkGrid: WalkGrid;
  /** Drawn floor plan — empty for skins that use baked scenery art. */
  rooms: FloorRoom[];
  floorDesks: FloorDesk[];
  floorProps: FloorProp[];
  doors: FloorDoor[];
}

const DEFAULT_MAP = { tileSize: 16, width: 40, height: 28 } as const;

const DEFAULT_STATIONS: Record<HiveStationId, { x: number; y: number }> = {
  planner_hq: { x: 20, y: 3 },
  research: { x: 6, y: 10 },
  coding: { x: 20, y: 12 },
  testing: { x: 34, y: 10 },
  deploy: { x: 20, y: 22 },
};

const DEFAULT_WAITING = { x: 8, y: 20 };

/** Six to an aisle, which is what the 40-tile default map has room for. */
const DEFAULT_AISLE = 6;

/**
 * Desks for the skins with no drawn floor plan, derived from the lane ceiling.
 *
 * Exactly `MAX_LANE_COUNT` seats, in aisles: `lane_count` is an operator
 * setting, and a row shorter than the ceiling drops runs off the end of it
 * (R7). Raising the server's ceiling past what this map has room for fails
 * `floorDesks.test.ts`'s in-bounds and walkable assertions, which is the right
 * place to find out.
 */
const DEFAULT_DESKS: readonly { x: number; y: number }[] = Array.from(
  { length: MAX_LANE_COUNT },
  (_, seat) => ({
    x: 8 + (seat % DEFAULT_AISLE) * 4,
    y: 14 + Math.floor(seat / DEFAULT_AISLE) * 5,
  }),
);

const DEFAULT_LAYOUT: HiveLayout = {
  map: DEFAULT_MAP,
  stationPositions: DEFAULT_STATIONS,
  waitingPosition: DEFAULT_WAITING,
  deskRow: DEFAULT_DESKS,
  zones: [],
  errands: [],
  receptionist: null,
  mdrStaff: [],
  hideStationSprites: false,
  walkGrid: createOpenWalkGrid(DEFAULT_MAP.width, DEFAULT_MAP.height),
  rooms: [],
  floorDesks: [],
  floorProps: [],
  doors: [],
};

const OFFICEPLACE_LAYOUT: HiveLayout = {
  map: OFFICEPLACE_MAP,
  stationPositions: OFFICEPLACE_STATIONS,
  waitingPosition: OFFICEPLACE_WAITING,
  deskRow: OFFICEPLACE_DESK_ROW,
  zones: OFFICEPLACE_ZONES,
  errands: OFFICEPLACE_ERRANDS,
  receptionist: OFFICEPLACE_RECEPTIONIST,
  mdrStaff: OFFICEPLACE_MDR_STAFF,
  hideStationSprites: true,
  walkGrid: createOfficeplaceOpenWalkGrid(),
  rooms: OFFICEPLACE_ROOMS,
  floorDesks: OFFICEPLACE_FLOOR_DESKS,
  floorProps: OFFICEPLACE_PROPS,
  doors: OFFICEPLACE_DOORS,
};

export function getWalkGridForSkin(skin: HiveSkinId): WalkGrid {
  return getHiveLayout(skin).walkGrid;
}

export function getHiveLayout(skin: HiveSkinId): HiveLayout {
  if (skin === "officeplace") return OFFICEPLACE_LAYOUT;
  return DEFAULT_LAYOUT;
}

