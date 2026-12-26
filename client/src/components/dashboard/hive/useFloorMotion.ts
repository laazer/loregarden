/**
 * One tiered clock for the whole floor, and the three animations it drives.
 *
 * `lg-hive-workplace-900`, R23–R26. Before this, `HiveCssAgent` opened one
 * uncapped `requestAnimationFrame` loop *per body* and repositioned it every
 * frame even standing still — twelve loops repainting a static office. Here
 * there is one chain for the whole floor, its rate chosen by `selectFrameRate`,
 * and it is **cancelled** when nothing moves rather than idling.
 *
 * Every animation names the state change it shows, and there are only three:
 *
 *  - a run started — its character walks in from the door;
 *  - a run ended — its character walks out, faster, and is then removed;
 *  - a run is running and live — the working pose at its desk.
 *
 * Errands, wandering and the badge pulse showed no state change and have left
 * the floor's path entirely (`lg-hive-workplace-901` owns the ones that do).
 *
 * Under reduced motion there is no loop at all: bodies are placed at their
 * desks, arrivals and departures are instant, and `requestAnimationFrame` is
 * never called. An rAF loop is covered by neither `index.css` nor
 * `MotionConfig`, so it has to ask the preference itself.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { tilePercent } from "../../../lib/hive/coords";
import { selectFrameRate, type HiveFrameRate } from "../../../lib/hive/frameRate";
import type { HiveLayout } from "../../../lib/hive/layouts";
import { findPathTiles, type TilePoint } from "../../../lib/hive/pathfinding";
import type { HiveAgentState } from "../../../lib/hive/worldModel";

/** Tiles per second walking in. The office's own pace. */
export const FLOOR_WALK_IN_TILES_PER_S = 4.5;
/** Leaving is brisker than arriving, so an ending run reads as leaving. */
export const FLOOR_WALK_OUT_TILES_PER_S = 6.75;

/** How many frames a pointer-down counts as interaction before the tier drops. */
const INTERACTION_FRAMES = 30;
/** Frame times kept for the debug readings. */
const FRAME_SAMPLES = 120;
/** Longest step the simulation will take at once, so a long gap is not a jump. */
const MAX_STEP_SECONDS = 0.1;

/** `null` is standing still: at a desk, or at the waiting position. */
export type FloorBodyPhase = "in" | "out";

export interface FloorDebugReadings {
  tier: HiveFrameRate;
  /** Null until the loop has run, which is honest rather than a zero. */
  frameP50: number | null;
  frameP95: number | null;
  bodies: number;
  desksOccupied: number;
  desksAvailable: number;
  repositioned: number;
}

interface BodyMotion {
  agent: HiveAgentState;
  pos: TilePoint;
  path: TilePoint[];
  index: number;
  phase: FloorBodyPhase | null;
  speed: number;
}

export interface FloorMotion {
  /** Bodies the feed has dropped that are still walking out. */
  departing: HiveAgentState[];
  /** Body id → what it is doing. Absent means standing at its desk. */
  phases: Record<string, FloorBodyPhase>;
  registerBody: (id: string, element: HTMLElement | null) => void;
  registerScene: (element: HTMLElement | null) => void;
  /** Null unless the debug seam is on; the ring buffer is not even written. */
  readings: FloorDebugReadings | null;
}

/** Where a body walks in from and out to: the layout's first door. */
function entryTile(layout: HiveLayout): TilePoint {
  const door = layout.doors[0];
  if (!door) return { ...layout.waitingPosition };
  return { x: door.x + Math.floor(door.w / 2), y: door.y + Math.floor(door.h / 2) };
}

function percentile(sorted: number[], fraction: number): number | null {
  if (sorted.length === 0) return null;
  const index = Math.min(sorted.length - 1, Math.floor(sorted.length * fraction));
  return Math.round(sorted[index]! * 100) / 100;
}

export function useFloorMotion({
  agents,
  layout,
  reducedMotion,
  debug,
}: {
  agents: readonly HiveAgentState[];
  layout: HiveLayout;
  reducedMotion: boolean;
  debug: boolean;
}): FloorMotion {
  const bodies = useRef(new Map<string, BodyMotion>());
  const elements = useRef(new Map<string, HTMLElement>());
  const scene = useRef<HTMLElement | null>(null);
  const seen = useRef(false);
  const frame = useRef(0);
  const lastFrameAt = useRef<number | null>(null);
  const sinceStep = useRef(0);
  const interactionFrames = useRef(0);
  const samples = useRef<number[]>([]);
  const repositioned = useRef(0);
  const tier = useRef<HiveFrameRate>(0);

  const [phases, setPhases] = useState<Record<string, FloorBodyPhase>>({});
  const [departing, setDeparting] = useState<HiveAgentState[]>([]);
  const [readings, setReadings] = useState<FloorDebugReadings | null>(null);

  const map = layout.map;

  /** Write every body's position (and the debug count) to the DOM. */
  const paint = useCallback(() => {
    let moved = 0;
    for (const [id, body] of bodies.current) {
      const element = elements.current.get(id);
      if (!element) continue;
      const pos = tilePercent(body.pos, map);
      if (element.style.left !== pos.left || element.style.top !== pos.top) moved += 1;
      element.style.left = pos.left;
      element.style.top = pos.top;
    }
    repositioned.current = moved;
  }, [map]);

  /** The phases React needs to render, published only when one has changed. */
  const publishPhases = useCallback(() => {
    const next: Record<string, FloorBodyPhase> = {};
    for (const [id, body] of bodies.current) {
      if (body.phase !== null) next[id] = body.phase;
    }
    setPhases((current) => {
      const sameSize = Object.keys(current).length === Object.keys(next).length;
      if (sameSize && Object.entries(next).every(([id, phase]) => current[id] === phase)) {
        return current;
      }
      return next;
    });
  }, []);

  /** The ids the feed is currently showing, read by the departure publisher. */
  const agentIdsRef = useRef<string[]>([]);
  agentIdsRef.current = agents.map((agent) => agent.id);

  const publishDeparting = useCallback(() => {
    const live = new Set(agentIdsRef.current);
    const leaving = [...bodies.current.values()]
      .filter((body) => !live.has(body.agent.id))
      .map((body) => body.agent);
    setDeparting((current) =>
      current.length === leaving.length &&
      current.every((agent, index) => agent === leaving[index])
        ? current
        : leaving,
    );
  }, []);

  const anyMoving = useCallback(
    () => [...bodies.current.values()].some((body) => body.phase !== null),
    [],
  );

  const stop = useCallback(() => {
    if (frame.current !== 0) {
      cancelAnimationFrame(frame.current);
      frame.current = 0;
    }
    lastFrameAt.current = null;
  }, []);

  const step = useCallback(
    (seconds: number) => {
      let changed = false;
      for (const [id, body] of [...bodies.current]) {
        if (body.phase === null) continue;
        const next = body.path[body.index];
        if (!next) {
          if (body.phase === "out") {
            bodies.current.delete(id);
          } else {
            body.phase = null;
          }
          changed = true;
          continue;
        }
        const dx = next.x - body.pos.x;
        const dy = next.y - body.pos.y;
        const distance = Math.hypot(dx, dy);
        if (distance < 0.05) {
          body.pos = { ...next };
          body.index += 1;
          continue;
        }
        const travelled = Math.min(distance, body.speed * seconds);
        body.pos = {
          x: body.pos.x + (dx / distance) * travelled,
          y: body.pos.y + (dy / distance) * travelled,
        };
      }
      paint();
      if (changed) {
        publishPhases();
        publishDeparting();
      }
    },
    [paint, publishDeparting, publishPhases],
  );

  const publishReadings = useCallback(() => {
    const sorted = [...samples.current].sort((a, b) => a - b);
    setReadings({
      tier: tier.current,
      frameP50: percentile(sorted, 0.5),
      frameP95: percentile(sorted, 0.95),
      bodies: bodies.current.size,
      desksOccupied: [...bodies.current.values()].filter((body) => body.agent.hasDesk).length,
      desksAvailable: layout.deskRow.length,
      repositioned: repositioned.current,
    });
  }, [layout.deskRow.length]);
  const publishReadingsRef = useRef(publishReadings);
  publishReadingsRef.current = publishReadings;

  const loop = useCallback(
    (now: number) => {
      // `frame.current` still holds the handle that just fired, so parking
      // below goes through `stop()` and really does cancel it.
      const previous = lastFrameAt.current;
      lastFrameAt.current = now;
      if (previous !== null && debug) {
        samples.current.push(now - previous);
        if (samples.current.length > FRAME_SAMPLES) samples.current.shift();
      }

      const rate = selectFrameRate({
        interacting: interactionFrames.current > 0,
        anyMoving: anyMoving(),
        reducedMotion,
      });
      tier.current = rate;
      if (interactionFrames.current > 0) interactionFrames.current -= 1;

      if (rate === 0) {
        // Parked, not idling: nothing to recompute until input or data wakes it.
        stop();
        if (debug) publishReadingsRef.current();
        return;
      }


      const elapsed = previous === null ? 1000 / rate : now - previous;
      sinceStep.current += elapsed;
      const interval = 1000 / rate;
      if (sinceStep.current >= interval) {
        step(Math.min(sinceStep.current / 1000, MAX_STEP_SECONDS));
        sinceStep.current = 0;
      }
      if (debug) publishReadingsRef.current();
      frame.current = requestAnimationFrame(loop);
    },
    [anyMoving, debug, reducedMotion, step, stop],
  );

  const wake = useCallback(() => {
    if (reducedMotion) return;
    if (frame.current !== 0) return;
    frame.current = requestAnimationFrame(loop);
  }, [loop, reducedMotion]);

  const registerBody = useCallback((id: string, element: HTMLElement | null) => {
    if (element === null) elements.current.delete(id);
    else elements.current.set(id, element);
  }, []);

  const registerScene = useCallback((element: HTMLElement | null) => {
    scene.current = element;
  }, []);

  // A pointer on the floor is the one case 60 fps exists for. A native listener
  // rather than a React handler, so a bare `pointerdown` event reaches it.
  useEffect(() => {
    const element = scene.current;
    if (!element) return;
    const onPointerDown = () => {
      interactionFrames.current = INTERACTION_FRAMES;
      wake();
    };
    element.addEventListener("pointerdown", onPointerDown);
    return () => element.removeEventListener("pointerdown", onPointerDown);
  }, [wake]);

  useEffect(() => stop, [stop]);

  // The diff that decides what moves, before paint: a class applied a frame
  // late reads as a body that teleported.
  useLayoutEffect(() => {
    const door = entryTile(layout);
    const live = new Map(agents.map((agent) => [agent.id, agent]));
    const first = !seen.current;
    seen.current = true;
    let changed = false;

    for (const agent of agents) {
      const existing = bodies.current.get(agent.id);
      if (!existing) {
        const walksIn = !first && !reducedMotion;
        const start = walksIn ? door : agent.desk;
        bodies.current.set(agent.id, {
          agent,
          pos: { ...start },
          path: walksIn ? findPathTiles(start, agent.desk, layout.walkGrid) : [],
          index: 1,
          phase: walksIn ? "in" : null,
          speed: FLOOR_WALK_IN_TILES_PER_S,
        });
        changed = true;
        continue;
      }
      existing.agent = agent;
      if (existing.phase === "out") {
        // The run came back before its character reached the door.
        existing.phase = null;
        existing.path = [];
        existing.speed = FLOOR_WALK_IN_TILES_PER_S;
        changed = true;
      }
      const atDesk =
        Math.abs(existing.pos.x - agent.desk.x) < 0.05 &&
        Math.abs(existing.pos.y - agent.desk.y) < 0.05;
      if (existing.phase === null && !atDesk) {
        if (reducedMotion) {
          existing.pos = { ...agent.desk };
        } else {
          existing.path = findPathTiles(existing.pos, agent.desk, layout.walkGrid);
          existing.index = 1;
          existing.phase = "in";
        }
        changed = true;
      }
    }

    for (const [id, body] of [...bodies.current]) {
      if (live.has(id) || body.phase === "out") continue;
      changed = true;
      if (reducedMotion) {
        bodies.current.delete(id);
        continue;
      }
      body.phase = "out";
      body.speed = FLOOR_WALK_OUT_TILES_PER_S;
      body.path = findPathTiles(body.pos, door, layout.walkGrid);
      body.index = 1;
    }

    paint();
    publishPhases();
    publishDeparting();
    if (debug) publishReadingsRef.current();
    if (changed || anyMoving()) wake();
  }, [
    agents,
    anyMoving,
    debug,
    layout,
    paint,
    publishDeparting,
    publishPhases,
    reducedMotion,
    wake,
  ]);

  return { departing, phases, registerBody, registerScene, readings: debug ? readings : null };
}
