/**
 * The Hive layouts, as a barrel.
 *
 * The definitions live in `layoutCatalog.ts`; this is the door every caller
 * comes through, so a new skin's file does not become a new import path across
 * the tree.
 */

export { getHiveLayout, getWalkGridForSkin, type HiveLayout } from "./layoutCatalog";
export {
  type FloorDesk,
  type FloorDoor,
  type FloorProp,
  type FloorRoom,
  type HiveLayoutZone,
  type HiveOfficeErrand,
  type HiveOfficeReceptionist,
  type HiveOfficeResident,
} from "./officeplaceLayout";
export { createOfficeplaceOpenWalkGrid, createOfficeplaceWalkGrid } from "./walkGrid";
