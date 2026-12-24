// kept-for: lg-hive-office-2869 - test-design typed stub; wired in implement stage
import type { HiveOfficeErrand } from "./layouts/officeplaceLayout";
import type { TilePoint, WalkGrid } from "./pathfinding";
import type { HiveAgentMotion } from "./worldModel";

export const TILE_SPEED = 4.5;
export const IDLE_BEFORE_ERRAND_MS = 4500;
export const ERRAND_PAUSE_MS = 3000;

export interface AgentSegment {
  from: TilePoint;
  target: TilePoint;
  path: TilePoint[];
  t0Scene: number;
}

export interface AgentPose {
  tile: TilePoint;
  walking: boolean;
  walkElapsedMs: number;
  errandLabel: string | null;
}

export function stableErrandIndex(_agentId: string, _count: number, _salt: number): number {
  throw new Error("stableErrandIndex: not implemented (lg-hive-office-2869)");
}

export function retarget(
  _prev: AgentSegment | null,
  _target: TilePoint,
  _sceneNow: number,
  _grid: WalkGrid,
  _desk: TilePoint,
): AgentSegment {
  throw new Error("retarget: not implemented (lg-hive-office-2869)");
}

export function poseAt(
  _segment: AgentSegment,
  _errands: readonly HiveOfficeErrand[],
  _desk: TilePoint,
  _motion: HiveAgentMotion,
  _sceneNow: number,
  _agentId: string,
  _grid: WalkGrid,
): AgentPose {
  throw new Error("poseAt: not implemented (lg-hive-office-2869)");
}
