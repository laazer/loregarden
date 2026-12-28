// `lg-hive-office-3540` wired this module back into the floor: `useFloorMotion`
// reads every body's place from `poseAt` at the injected clock's scene time
// instead of integrating it from rAF deltas, which is what lets the floor render
// any instant, resume mid-walk after a remount and freeze while the tab is hidden.
import type { HiveOfficeErrand } from "./layouts/officeplaceLayout";
import { findPathTiles, type TilePoint, type WalkGrid } from "./pathfinding";
import { HIVE_WALK_TILES_PER_S } from "./speed";
import type { HiveAgentMotion } from "./worldModel";

export const IDLE_BEFORE_ERRAND_MS = 4500;
export const ERRAND_PAUSE_MS = 3000;
/** Maximum errand cycles retained per segment schedule regardless of scene time. */
export const MAX_RETAINED_ERRAND_CYCLES = 4;
/** How near the desk a walk must end for an idle agent to start errands. */
const AT_DESK_TILES = 0.2;

/** One walk: from where the agent stood at `t0Scene` along `path` to `target`. */
export interface AgentSegment {
  from: TilePoint;
  target: TilePoint;
  path: TilePoint[];
  t0Scene: number;
}

export interface AgentPose {
  tile: TilePoint;
  walking: boolean;
  /** Scene ms since the current walk leg began; 0 when standing. */
  walkElapsedMs: number;
  errandLabel: string | null;
}

interface Polyline {
  points: TilePoint[];
  /** Distance from `points[0]` to each point, in tiles. */
  cum: number[];
  length: number;
  durationMs: number;
}

interface ErrandCycle {
  label: string;
  /** Scene ms after desk arrival at which each phase of this cycle begins. */
  startAt: number;
  toAt: number;
  pauseAt: number;
  backAt: number;
  endAt: number;
  to: Polyline;
  back: Polyline;
}

interface ErrandSchedule {
  agentId: string;
  errands: readonly HiveOfficeErrand[];
  grid: WalkGrid;
  /** Absolute index (0 = first cycle after arrival) of `cycles[0]`. */
  base: number;
  /** The most recent cycles, at most `MAX_RETAINED_ERRAND_CYCLES`. */
  cycles: ErrandCycle[];
}

const pathCache = new WeakMap<WalkGrid, Map<string, TilePoint[]>>();
const segmentWalks = new WeakMap<AgentSegment, Polyline>();
const errandSchedules = new WeakMap<AgentSegment, ErrandSchedule>();

export function stableErrandIndex(agentId: string, count: number, salt: number): number {
  let hash = salt;
  for (let i = 0; i < agentId.length; i++) {
    hash = (hash * 31 + agentId.charCodeAt(i)) | 0;
  }
  return Math.abs(hash) % count;
}

function cachedPath(from: TilePoint, to: TilePoint, grid: WalkGrid): TilePoint[] {
  let byGrid = pathCache.get(grid);
  if (!byGrid) {
    byGrid = new Map();
    pathCache.set(grid, byGrid);
  }
  const k = `${from.x},${from.y}>${to.x},${to.y}`;
  let path = byGrid.get(k);
  if (!path) {
    path = findPathTiles(from, to, grid);
    byGrid.set(k, path);
  }
  return path;
}

function polyline(from: TilePoint, path: readonly TilePoint[]): Polyline {
  const points: TilePoint[] = [{ x: from.x, y: from.y }];
  const cum = [0];
  for (const p of path) {
    const last = points[points.length - 1]!;
    const d = Math.hypot(p.x - last.x, p.y - last.y);
    if (d === 0) continue;
    points.push({ x: p.x, y: p.y });
    cum.push(cum[cum.length - 1]! + d);
  }
  const length = cum[cum.length - 1]!;
  return { points, cum, length, durationMs: (length / HIVE_WALK_TILES_PER_S) * 1000 };
}

function pointAt(line: Polyline, elapsedMs: number): TilePoint {
  const d = (elapsedMs * HIVE_WALK_TILES_PER_S) / 1000;
  const { points, cum } = line;
  if (d <= 0) return { ...points[0]! };
  if (d >= line.length) return { ...points[points.length - 1]! };
  let i = 1;
  while (cum[i]! < d) i += 1;
  const a = points[i - 1]!;
  const b = points[i]!;
  const f = (d - cum[i - 1]!) / (cum[i]! - cum[i - 1]!);
  return { x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f };
}

function walkOf(segment: AgentSegment): Polyline {
  let line = segmentWalks.get(segment);
  if (!line) {
    line = polyline(segment.from, segment.path);
    segmentWalks.set(segment, line);
  }
  return line;
}

function lastPoint(line: Polyline): TilePoint {
  return line.points[line.points.length - 1]!;
}

function scheduleFor(
  segment: AgentSegment,
  agentId: string,
  errands: readonly HiveOfficeErrand[],
  grid: WalkGrid,
): ErrandSchedule {
  const cached = errandSchedules.get(segment);
  if (cached && cached.agentId === agentId && cached.errands === errands && cached.grid === grid) {
    return cached;
  }
  const fresh: ErrandSchedule = { agentId, errands, grid, base: 0, cycles: [] };
  errandSchedules.set(segment, fresh);
  return fresh;
}

function buildCycle(schedule: ErrandSchedule, home: TilePoint, index: number, startAt: number): ErrandCycle {
  const { errands, agentId, grid } = schedule;
  const spot = errands[stableErrandIndex(agentId, errands.length, index + 1)]!;
  const to = polyline(home, cachedPath(home, spot.stand, grid));
  const spotEnd = lastPoint(to);
  const back = polyline(spotEnd, cachedPath(spotEnd, home, grid));
  const toAt = startAt + IDLE_BEFORE_ERRAND_MS;
  const pauseAt = toAt + to.durationMs;
  const backAt = pauseAt + ERRAND_PAUSE_MS;
  return { label: spot.label, startAt, toAt, pauseAt, backAt, endAt: backAt + back.durationMs, to, back };
}

/**
 * Extend `schedule` until a cycle covers `tau`, then return that cycle. Each cycle is at least
 * idle + pause long, so this terminates. Only the newest cycles are kept; a `tau` before them
 * replays the schedule from arrival, which is deterministic, so it draws the same cycle.
 */
function cycleAt(schedule: ErrandSchedule, home: TilePoint, tau: number): ErrandCycle {
  if (schedule.cycles.length > 0 && tau < schedule.cycles[0]!.startAt) {
    schedule.base = 0;
    schedule.cycles = [];
  }
  const { cycles } = schedule;
  while (cycles.length === 0 || cycles[cycles.length - 1]!.endAt <= tau) {
    const startAt = cycles.length === 0 ? 0 : cycles[cycles.length - 1]!.endAt;
    cycles.push(buildCycle(schedule, home, schedule.base + cycles.length, startAt));
    if (cycles.length > MAX_RETAINED_ERRAND_CYCLES) {
      cycles.shift();
      schedule.base += 1;
    }
  }
  let lo = 0;
  let hi = cycles.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (cycles[mid]!.endAt <= tau) lo = mid + 1;
    else hi = mid;
  }
  return cycles[lo]!;
}

function errandPose(cycle: ErrandCycle, home: TilePoint, tau: number): AgentPose {
  if (tau < cycle.toAt)
    return {
      tile: { ...home },
      walking: false,
      walkElapsedMs: 0,
      errandLabel: null,
    };
  if (tau < cycle.pauseAt) {
    const t = tau - cycle.toAt;
    return {
      tile: pointAt(cycle.to, t),
      walking: true,
      walkElapsedMs: t,
      errandLabel: cycle.label,
    };
  }
  if (tau < cycle.backAt) {
    return {
      tile: { ...lastPoint(cycle.to) },
      walking: false,
      walkElapsedMs: 0,
      errandLabel: cycle.label,
    };
  }
  const t = tau - cycle.backAt;
  return {
    tile: pointAt(cycle.back, t),
    walking: true,
    walkElapsedMs: t,
    errandLabel: cycle.label,
  };
}

/** Read-only introspection: number of errand cycles currently retained for `segment`. */
export function retainedErrandCycles(segment: AgentSegment): number {
  return errandSchedules.get(segment)?.cycles.length ?? 0;
}

/**
 * Start a walk to `target` at `sceneNow`. It begins at `from` when given (the agent's full
 * pose, errands included), else where `prev`'s walk puts the agent then, else at the desk.
 */
export function retarget(
  prev: AgentSegment | null,
  target: TilePoint,
  sceneNow: number,
  grid: WalkGrid,
  desk: TilePoint,
  from?: TilePoint,
): AgentSegment {
  const start = from ?? (prev ? pointAt(walkOf(prev), sceneNow - prev.t0Scene) : desk);
  return {
    from: { x: start.x, y: start.y },
    target: { x: target.x, y: target.y },
    path: findPathTiles(start, target, grid),
    t0Scene: sceneNow,
  };
}

/** One tile-to-tile leg of a walk: the pair a facing is read from. */
export interface WalkLeg {
  from: TilePoint;
  to: TilePoint;
}

/**
 * The polyline leg the agent is on `elapsedMs` into `segment`'s walk, or `null` once the
 * walk is over (a walk with no length is over at once).
 *
 * `lg-hive-office-3540`. A sibling of `poseAt`, not a field on `AgentPose`: the floor's
 * held facing is tile to tile (`lg-hive-office-2783` R1), and once a body no longer
 * carries `path`/`index` this is the only way left to read that pair. Differencing two
 * poses would answer with the FRACTIONAL direction instead, which is right most of the
 * time and wrong exactly at a leg boundary and at a low frame rate — the frame-rate
 * dependence R1 exists to forbid. It reuses the same cached polyline `poseAt` reads, so
 * the leg and the place can never disagree about where the walk has got to.
 */
export function walkLegAt(segment: AgentSegment, elapsedMs: number): WalkLeg | null {
  const line = walkOf(segment);
  if (elapsedMs >= line.durationMs || line.length === 0) return null;
  const d = Math.max(0, (elapsedMs * HIVE_WALK_TILES_PER_S) / 1000);
  const { points, cum } = line;
  let i = 1;
  while (i < points.length - 1 && cum[i]! <= d) i += 1;
  return { from: { ...points[i - 1]! }, to: { ...points[i]! } };
}

/**
 * Where an agent is at `sceneNow`: walking `segment`, then, if it is idle and the walk ended at
 * its desk, an endless errand cycle (idle, walk to a spot, pause, walk back) timed from arrival.
 */
export function poseAt(
  segment: AgentSegment,
  errands: readonly HiveOfficeErrand[],
  desk: TilePoint,
  motion: HiveAgentMotion,
  sceneNow: number,
  agentId: string,
  grid: WalkGrid,
): AgentPose {
  const walk = walkOf(segment);
  const elapsed = Math.max(0, sceneNow - segment.t0Scene);
  if (elapsed < walk.durationMs) {
    return {
      tile: pointAt(walk, elapsed),
      walking: true,
      walkElapsedMs: elapsed,
      errandLabel: null,
    };
  }
  const home = lastPoint(walk);
  const atDesk = Math.abs(home.x - desk.x) < AT_DESK_TILES && Math.abs(home.y - desk.y) < AT_DESK_TILES;
  if (motion !== "idle" || errands.length === 0 || !atDesk) {
    return {
      tile: { ...home },
      walking: false,
      walkElapsedMs: 0,
      errandLabel: null,
    };
  }
  const tau = elapsed - walk.durationMs;
  return errandPose(cycleAt(scheduleFor(segment, agentId, errands, grid), home, tau), home, tau);
}
