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
 *
 * `lg-hive-office-2783` amends "cancelled when nothing moves" rather than
 * contradicting it (design D6's note). A body at its desk can now STEP sprite
 * frames while standing perfectly still, so the loop also runs while any body is
 * in a stepping state (walking or working, D5) whose resolved animation has more
 * than one frame. The second half is what keeps the park: at least one run is
 * live for 52.1% of wall clock against a ~1.7% loop duty cycle today, and in the
 * contract example `typing` falls back to a single-frame `idle`, so waking for
 * every live run would spend that 52.1% at 15 fps with nothing changing.
 *
 * The frame a body draws is a pure function of SCENE time, which is what makes a
 * hidden tab (criterion 7) and a data refetch (criterion 4) one rule rather than
 * two mechanisms: `HiveClock` already re-rates scene time to 0 on
 * `visibilitychange`, and a refetch does not move the clock. Nothing here adds a
 * listener or a piece of state for either.
 *
 * `lg-hive-office-3540` makes the body's PLACE the same kind of answer. The loop
 * used to integrate `body.pos` from frame deltas, so where a body stood was path
 * state: it could not be rendered at an arbitrary instant, it restarted on a
 * remount, and a pumped frame moved it whether or not any scene time had passed.
 * Now each body carries an `AgentSegment` — one walk, from a tile at a scene
 * instant — held in the `HiveClock` ledger under `body:<id>` so it outlives the
 * floor, and its place, its bob phase and its facing leg at any instant are
 * `agentMotion`'s `poseAt`/`walkLegAt` of that segment and that instant. The loop
 * stops being a simulation and becomes a repaint pump.
 *
 * The pose is also RENDERED, not only written by the loop: `HiveCssAgent` takes
 * `left`/`top` and the bob's delay as props. "Renders at its scene-time position
 * with no frame pumped" and "a remount resumes" are claims about a render, and one
 * pure function feeding both call sites is what stops them disagreeing.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import {
  poseAt,
  retarget,
  walkLegAt,
  type AgentPose,
  type AgentSegment,
  type WalkLeg,
} from "../../../lib/hive/agentMotion";
import {
  HIVE_INITIAL_FACING,
  drawnMotionFor,
  facingFor,
  frameAt,
  resolveBodyAnimation,
  sameBodyDraw,
  type BodyDraw,
} from "../../../lib/hive/bodyAnimation";
import { tilePercent } from "../../../lib/hive/coords";
import { selectFrameRate, type HiveFrameRate } from "../../../lib/hive/frameRate";
import type { HiveLayout } from "../../../lib/hive/layouts";
import { HIVE_WALK_OUT_TILES_PER_S, HIVE_WALK_TILES_PER_S } from "../../../lib/hive/speed";
import type { TilePoint, WalkGrid } from "../../../lib/hive/pathfinding";
import { cropStyle } from "../../../lib/hive/spriteBundle/crop";
import { measureSheet, sheetSize } from "../../../lib/hive/spriteBundle/sheetSize";
import type { HiveDirection, SpriteBundle } from "../../../lib/hive/spriteBundle/types";
import { reportSpriteLoadFailure } from "../../../lib/hive/spriteLoadFailures";
import type { HiveAgentState } from "../../../lib/hive/worldModel";
import type { HiveClockValue } from "./HiveClock";

/** How many frames a pointer-down counts as interaction before the tier drops. */
const INTERACTION_FRAMES = 30;
/** Frame times kept for the debug readings. */
const FRAME_SAMPLES = 120;
/** How near its desk a body counts as standing on it. */
const AT_DESK_TILES = 0.05;
/**
 * One turn of the 2px bob, in ms, which is what the walking body's `animationDelay`
 * is taken modulo so a remount resumes the cycle rather than restarting it.
 *
 * 500, not 450: `HiveCssFloor.css`'s `--walk-in|--walk-out` rule (0.5s) and its
 * `--walking` rule (0.45s) have the same specificity and a walking body carries both
 * classes, so the later one wins (design D3).
 */
const BOB_CYCLE_MS = 500;
/** The floor passes `poseAt` no errands (spec C-4); one frozen array, so no identity churn. */
const NO_ERRANDS: readonly never[] = Object.freeze([]);
/** Ledger keys for the walk a body is a reading of. Mirrors `HiveCssFloor`'s `flyer:`. */
const BODY_KEY_PREFIX = "body:";

function bodyKey(id: string): string {
  return `${BODY_KEY_PREFIX}${id}`;
}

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

/**
 * One body, and the walk its place is read from.
 *
 * This object IS the `body:<id>` ledger entry (`lg-hive-office-3540`): the floor
 * recalls it on mount rather than building a fresh one, which is the whole of
 * criterion 2 — a floor remounted mid-stride resumes the walk it was already
 * walking. `agent` is refreshed from the feed on every diff, so the ledger holds a
 * reference to one `HiveAgentState` per live run and the sweep below drops it with
 * the run.
 */
interface BodyMotion {
  agent: HiveAgentState;
  /** The walk this body's place at any instant is `poseAt` of. */
  segment: AgentSegment;
  /** Where it is heading; `null` once the walk is over and it is standing still. */
  phase: FloorBodyPhase | null;
  /**
   * The direction this body faces, HELD (criterion 1). Written only where the walk's
   * current LEG gives a non-null delta, which is the whole of the criterion: a body
   * that walked east stands facing east because nothing resets it when it stops.
   */
  facing: HiveDirection;
}

/** What a body renders: where it stands, and the phase its bob resumes at. */
export interface FloorBodyPose {
  left: string;
  top: string;
  /** A NEGATIVE ms delay that resumes the bob mid-cycle; `null` for a body standing still. */
  bobDelayMs: number | null;
}

/**
 * Scene ms into this body's walk, with the walk-out's brisker rate applied.
 *
 * The scale is written inline and bound to no name on purpose (spec C-2/D-5):
 * `poseAt` is single-speed by design and `oneWalkSpeedBinding.test.ts` refuses a
 * second declared walking speed anywhere under these two trees. This is the floor's
 * one two-speed call site, so the ratio lives here and nowhere else.
 */
function elapsedFor(body: BodyMotion, sceneNow: number): number {
  const raw = Math.max(0, sceneNow - body.segment.t0Scene);
  if (body.phase !== "out") return raw;
  return raw * (HIVE_WALK_OUT_TILES_PER_S / HIVE_WALK_TILES_PER_S);
}

/** Where this body is at `sceneNow`: one pure function, read by the paint AND the render. */
function poseFor(body: BodyMotion, sceneNow: number, grid: WalkGrid): AgentPose {
  return poseAt(
    body.segment,
    NO_ERRANDS,
    body.agent.desk,
    body.agent.motion,
    // `poseAt` takes an instant, not an elapsed, so the walk-out's scaled elapsed is
    // handed back as one. Its own clamp to >= 0 is unchanged.
    body.segment.t0Scene + elapsedFor(body, sceneNow),
    body.agent.id,
    grid,
  );
}

/** The leg this body is on at `sceneNow`, or `null` once its walk is over. */
function legFor(body: BodyMotion, sceneNow: number): WalkLeg | null {
  return walkLegAt(body.segment, elapsedFor(body, sceneNow));
}


export interface FloorMotion {
  /** Bodies the feed has dropped that are still walking out. */
  departing: HiveAgentState[];
  /** Body id → what it is doing. Absent means standing at its desk. */
  phases: Record<string, FloorBodyPhase>;
  /**
   * Body id → the direction it faces, HELD when it stops (lg-hive-office-2783,
   * criterion 1 / spec R1). `facingFor` is pure and cannot hold anything, so the
   * hold is this hook's: it is written only where a path step gives a non-null
   * delta. Published with the same changed-only discipline as `phases`, so a body
   * walking the same way causes no React render and a refetch hands back the same
   * object (criterion 4).
   */
  facing: Record<string, HiveDirection>;
  /**
   * Body id → the animation the bundle actually RESOLVED for it, absent for a body
   * drawing a static sprite. The asked-for animation is the typed table's and every
   * reader can look it up; what only this hook knows is what the bundle substituted.
   *
   * Published, not written imperatively, because the class that suppresses the 2px
   * bob (D9) rides on it and React owns `className`. Changed-only, so it is a state
   * change rather than a per-frame one.
   */
  drawnAnimations: Record<string, string>;
  /**
   * Body id → where it stands and how its bob is phased, at the instant React is
   * rendering. Recomputed every render rather than published as state: it is the
   * SAME `poseFor` the per-frame paint writes (spec C-6), so a render with no frame
   * pumped is already right and a remount resumes rather than restarts. Absent for a
   * body the layout effect has not diffed yet; the paint below writes it then.
   */
  poses: Record<string, FloorBodyPose>;
  registerBody: (id: string, element: HTMLElement | null) => void;
  /** The bundle cell the loop draws frames into. Null for a body with no bundle entry. */
  registerCell: (id: string, element: HTMLElement | null) => void;
  registerScene: (element: HTMLElement | null) => void;
  /** Null unless the debug seam is on; the ring buffer is not even written. */
  readings: FloorDebugReadings | null;
}

/** Published before the first body exists; one frozen object, so identity holds. */
const NO_FACING: Record<string, HiveDirection> = Object.freeze({});
const NO_ANIMATIONS: Record<string, string> = Object.freeze({});

/** Published before the first body exists; one frozen object, so identity holds. */
const NO_POSES: Record<string, FloorBodyPose> = Object.freeze({});

/** What this body draws now, from the world model's own fields. */
function drawFor(body: BodyMotion, bundle: SpriteBundle | undefined): BodyDraw | null {
  return resolveBodyAnimation(
    bundle,
    body.agent.character,
    drawnMotionFor(body.agent.motion, body.phase !== null),
    body.facing,
  );
}

/**
 * The direction the body's current walk LEG points, held where the leg gives nothing.
 *
 * Tile to tile, which is what spec R1's input is: the fractional position between two
 * tiles would make the facing depend on the frame rate, and so would recovering the
 * direction by differencing two poses (`lg-hive-office-3540` spec C-7). The leg comes
 * from `walkLegAt`, which reads the same cached polyline `poseAt` does.
 */
function faceAlongLeg(body: BodyMotion, leg: WalkLeg | null): boolean {
  if (!leg) return false;
  const faced = facingFor(leg.from, leg.to);
  if (faced === null || faced === body.facing) return false;
  body.facing = faced;
  return true;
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
  bundle,
  clock,
}: {
  agents: readonly HiveAgentState[];
  layout: HiveLayout;
  reducedMotion: boolean;
  debug: boolean;
  /** The bundle these bodies draw from. Omitted is the static-sprite branch for every body. */
  bundle?: SpriteBundle;
  /**
   * The floor's clock AND its motion ledger. Not just `sceneNow()`: the walks live in
   * the ledger so they outlive the floor (criterion 2), and this hook owns their
   * `body:` keys end to end — it both deletes one with its body and sweeps the keys no
   * body answers for (spec D-4). `HiveClockProvider` memoises the value once, so this
   * is a stable reference and no callback below is rebuilt by it.
   */
  clock: HiveClockValue;
}): FloorMotion {
  const bodies = useRef(new Map<string, BodyMotion>());
  const elements = useRef(new Map<string, HTMLElement>());
  const cells = useRef(new Map<string, HTMLElement>());
  const draws = useRef(new Map<string, BodyDraw>());
  /**
   * Bodies whose own sheet probe failed, by body id (spec R11).
   *
   * Keyed per body and not per sheet url on purpose: two bodies may draw from
   * different sheets, and one failing sheet must not drop a body whose own sheet
   * loaded. Holding the id here keeps the body out of `drawnAnimations`, which drops
   * its `cellRef`, which hands the cell back to `HiveSprite` — so an owned cell that
   * fails reaches the same `failed` state the unowned branch does and draws the same
   * fallback, instead of an empty aspect-ratio box.
   *
   * This is NOT a failure cache: nothing here is keyed by url, and an id is cleared
   * the moment the body's draw changes, so the next body needing that sheet probes it
   * again (`sheetSize.ts` deliberately keeps failures out of `sizes` for the same
   * reason). What it does not do is re-probe the SAME sheet for the same body on its
   * own — the live floor has no Retry control, and recovery comes with the body's
   * next draw.
   */
  const failedBodies = useRef(new Set<string>());
  const scene = useRef<HTMLElement | null>(null);
  const seen = useRef(false);
  const frame = useRef(0);
  const lastFrameAt = useRef<number | null>(null);
  const sinceStep = useRef(0);
  /** Scene instant the last repaint read, so a jumped clock is drawn on the next frame. */
  const lastStepScene = useRef<number | null>(null);
  const interactionFrames = useRef(0);
  const samples = useRef<number[]>([]);
  const repositioned = useRef(0);
  const tier = useRef<HiveFrameRate>(0);

  const [phases, setPhases] = useState<Record<string, FloorBodyPhase>>({});
  const [facing, setFacing] = useState<Record<string, HiveDirection>>(NO_FACING);
  const [drawnAnimations, setDrawnAnimations] =
    useState<Record<string, string>>(NO_ANIMATIONS);
  const [departing, setDeparting] = useState<HiveAgentState[]>([]);
  const [readings, setReadings] = useState<FloorDebugReadings | null>(null);

  const map = layout.map;

  /**
   * Write every body's position, and the frame its bundle cell draws, to the DOM.
   *
   * Imperative on purpose: `lg-hive-workplace-900` removed a React render per body
   * per frame and this must not put one back, so the crop is written here rather
   * than rendered. The frame is `frameAt(scene time)` — no per-body anchor, so a
   * hidden tab and a refetch both leave it exactly where it was.
   */
  const paint = useCallback(() => {
    let moved = 0;
    const at = clock.sceneNow();
    for (const [id, body] of bodies.current) {
      const element = elements.current.get(id);
      if (element) {
        const pos = tilePercent(poseFor(body, at, layout.walkGrid).tile, map);
        if (element.style.left !== pos.left || element.style.top !== pos.top) moved += 1;
        element.style.left = pos.left;
        element.style.top = pos.top;
      }
      const cell = cells.current.get(id);
      const draw = draws.current.get(id);
      if (!cell || !draw) continue;
      // Reduced motion and a holding state are the same write: frame 0 of this
      // body's OWN mapped animation, facing the direction it holds (D10).
      const index = reducedMotion || !draw.steps ? 0 : frameAt(draw.durations, at, draw.loop);
      const frame = draw.frames[index];
      if (!frame) continue;
      cell.dataset.spriteFrame = String(index);
      const style = cropStyle(
        {
          sheetUrl: draw.sheetUrl,
          rect: frame.rect,
          footAnchor: draw.footAnchor,
          mirrored: draw.mirrored,
        },
        sheetSize(draw.sheetUrl),
      );
      // Cleared rather than left behind where the crop has none: a stale
      // `scaleX(-1)` from a mirrored west is a body that walks east backwards.
      //
      // Hand-written rather than looped over `cropStyle`'s own keys, which would let
      // a property added there later reach the floor automatically. That change was
      // tried and reverted in this ticket's rework round: nothing covers `paint`'s
      // clear-on-transition behaviour (only `HiveSprite.test.tsx` asserts the mirror,
      // and that is React's path), and no criterion covers the fragility. Add a test
      // for a floor body that turns from west to east before making it generic.
      cell.style.backgroundImage = String(style.backgroundImage ?? "");
      cell.style.backgroundSize = String(style.backgroundSize ?? "");
      cell.style.backgroundPosition = String(style.backgroundPosition ?? "");
      cell.style.transform = String(style.transform ?? "");
      cell.style.transformOrigin = String(style.transformOrigin ?? "");
    }
    repositioned.current = moved;
    // The bob's `animationDelay` is deliberately NOT written here. Re-setting a
    // running animation's delay skips it ahead (the flyers re-key for exactly this
    // reason), so the phase is anchored once per render, where the element is also
    // the one being mounted after a remount — which is the instant criterion 2 reads.
  }, [clock, layout.walkGrid, map, reducedMotion]);
  const paintRef = useRef(paint);
  paintRef.current = paint;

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

  /**
   * The held facing of every body, published only when one has changed — the same
   * discipline as `phases`, so a body walking the same way causes no React render
   * and a refetch hands back the identical object (criterion 4).
   */
  const publishFacing = useCallback(() => {
    const next: Record<string, HiveDirection> = {};
    for (const [id, body] of bodies.current) next[id] = body.facing;
    setFacing((current) => {
      const sameSize = Object.keys(current).length === Object.keys(next).length;
      if (sameSize && Object.entries(next).every(([id, dir]) => current[id] === dir)) {
        return current;
      }
      return next;
    });
  }, []);

  /** What the bundle resolved for each body, on the same changed-only discipline. */
  const publishDrawnAnimations = useCallback(() => {
    const next: Record<string, string> = {};
    // A body whose sheet failed publishes no animation, so `HiveCssAgent` passes no
    // `cellRef` and `HiveSprite` draws the static fallback instead (R11).
    for (const [id, draw] of draws.current) {
      if (failedBodies.current.has(id)) continue;
      next[id] = draw.drawn;
    }
    setDrawnAnimations((current) => {
      const sameSize = Object.keys(current).length === Object.keys(next).length;
      if (sameSize && Object.entries(next).every(([id, name]) => current[id] === name)) {
        return current;
      }
      return next;
    });
  }, []);

  /**
   * Resolve what each body draws, and make sure the sheet it needs is measured.
   * Called at every state change, never per frame: the answer depends on motion,
   * phase, facing and the bundle, none of which a frame moves.
   */
  const syncDraws = useCallback(() => {
    let changed = false;
    for (const [id, body] of bodies.current) {
      const next = drawFor(body, bundle);
      if (sameBodyDraw(draws.current.get(id) ?? null, next)) continue;
      changed = true;
      if (!next) {
        draws.current.delete(id);
        failedBodies.current.delete(id);
        continue;
      }
      draws.current.set(id, next);
      // The draw changed, so whatever failed last time is a stale answer about a
      // sheet this body no longer asks for: let it probe again (R11).
      failedBodies.current.delete(id);
      if (sheetSize(next.sheetUrl) !== null) continue;
      const { sheetUrl } = next;
      const spriteKey = body.agent.character ?? body.agent.cast;
      void measureSheet(sheetUrl).then((size) => {
        // A repaint, not a wake: a measurement arriving under reduced motion must
        // draw the pose without scheduling a frame (criterion 6).
        if (size) {
          paintRef.current();
          return;
        }
        // A 404 is only this body's news while this body still asks for that sheet.
        // The probe can answer long after the body changed pose onto a sheet that
        // loaded; without this, a slow failure for an abandoned sheet would drop a
        // healthy body and toast a url it no longer draws — the very thing keying the
        // handover per body id was chosen to prevent (R11). Guarding the failure arm
        // only: a stale success is just a repaint, and other bodies may need it.
        if (draws.current.get(id)?.sheetUrl !== sheetUrl) return;
        // Hand the failure BACK to the body, per id, rather than only reporting it:
        // dropping it from `drawnAnimations` releases the cell to `HiveSprite`, which
        // draws the legacy PNG in production and the magenta marker in dev (R11).
        // `animated: true` so the toast names that fallback and not a standing pose
        // the owned cell never drew (R12).
        failedBodies.current.add(id);
        cells.current.delete(id);
        // Flushed, so the cell is back with `HiveSprite` BEFORE the panel and the
        // toast name the sheet. Announcing first would leave a window in which the
        // Alt+G list says a sprite failed while the dead owned cell is still on
        // screen — the empty aspect-ratio box this criterion exists to remove.
        flushSync(() => publishDrawnAnimations());
        reportSpriteLoadFailure(spriteKey, sheetUrl, { animated: true });
      });
    }
    for (const id of [...draws.current.keys()]) {
      if (bodies.current.has(id)) continue;
      draws.current.delete(id);
      failedBodies.current.delete(id);
      changed = true;
    }
    if (changed) publishDrawnAnimations();
  }, [bundle, publishDrawnAnimations]);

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

  /**
   * Is any body still mid-walk at this instant? Derived from the pose rather than from
   * a flag the loop sets, so a completed walk parks the loop on the very frame it ends.
   * While the tab is hidden scene time is frozen, so a mid-walk body reads as walking
   * and the loop keeps asking for frames a hidden browser never runs — which is what
   * today's loop does too, and is out of this ticket's scope (spec D-7).
   */
  const anyMoving = useCallback(() => {
    const at = clock.sceneNow();
    return [...bodies.current.values()].some(
      (body) => body.phase !== null && legFor(body, at) !== null,
    );
  }, [clock]);

  /**
   * D6: a body that is both in a stepping state and resolved to more than one frame.
   * `anyMoving` cannot answer this — a working body steps its desk pose while
   * standing perfectly still — and neither half alone is enough.
   */
  /**
   * Is any body stepping frames the loop still has to draw? (D6)
   *
   * A body whose sheet failed is excluded even though its `BodyDraw` is still in
   * `draws.current` with `steps: true`: the floor no longer owns its cell, it draws a
   * static sprite, and counting it would keep `selectFrameRate` answering 15 and the
   * loop re-requesting a frame for ever with nothing to write — the ambient loop D6
   * and `motion_v1.md` forbid. The draw is kept rather than deleted so the body
   * recovers on its next state change (R11); it is this question it must not answer.
   */
  const anyStepping = useCallback(
    () =>
      [...draws.current].some(([id, draw]) => draw.steps && !failedBodies.current.has(id)),
    [],
  );

  const stop = useCallback(() => {
    if (frame.current !== 0) {
      cancelAnimationFrame(frame.current);
      frame.current = 0;
    }
    lastFrameAt.current = null;
  }, []);

  /**
   * One repaint from the clock: no simulation, no delta, no argument.
   *
   * What it still decides is the two STATE changes a walk has — it ended, and the body
   * turned a corner — because both change what the bundle resolves and what React
   * renders. Where the body IS comes from `paint()` below, which reads the same pure
   * function the render does.
   */
  const step = useCallback(() => {
    const at = clock.sceneNow();
    let changed = false;
    let turned = false;
    for (const [id, body] of [...bodies.current]) {
      if (body.phase === null) continue;
      const leg = legFor(body, at);
      if (!leg) {
        // The walk is over at this instant. A departing body goes, and its ledger
        // entry goes with it rather than outliving the run (criterion 7).
        if (body.phase === "out") {
          bodies.current.delete(id);
          clock.forget(bodyKey(id));
        } else {
          body.phase = null;
        }
        changed = true;
        continue;
      }
      // Nothing is written where the leg's delta is zero: that hold IS criterion 1.
      if (faceAlongLeg(body, leg)) turned = true;
    }
    // Both change which animation and direction the bundle resolves, so the draws
    // are stale until this runs; the frame itself comes from paint() below.
    if (changed || turned) syncDraws();
    paint();
    if (changed) {
      publishPhases();
      publishDeparting();
    }
    if (turned) publishFacing();
  }, [clock, paint, publishDeparting, publishFacing, publishPhases, syncDraws]);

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
        anyStepping: anyStepping(),
        reducedMotion,
      });
      tier.current = rate;
      if (interactionFrames.current > 0) interactionFrames.current -= 1;

      if (rate === 0) {
        // One last repaint before parking. `anyMoving` is derived from the POSE
        // (`lg-hive-office-3540`), so a walk that ended between two frames reads as
        // not moving while its body still carries a phase and, for a departing body,
        // still exists — and the branch below would park without ever running the
        // step that clears the phase, removes the body and forgets its ledger entry.
        // Freezing a body one stride short of the door is what this costs; one
        // settling repaint is what it costs to avoid.
        if ([...bodies.current.values()].some((body) => body.phase !== null)) {
          step();
          // The rate above was computed BEFORE that step, and the step invalidated it:
          // `step()` calls `syncDraws()`, which rewrites the very `draws` that
          // `anyStepping()` reads. A body that walked in on a single-frame walk and
          // settled into a multi-frame desk pose is stepping now though it was not a
          // moment ago, so parking on the earlier answer freezes its pose for ever.
          // Re-ask instead (criterion 12). The sweep inside `syncDraws` is what keeps
          // this from becoming the opposite bug: a departed body's draw is gone by the
          // time the question is asked again, so an empty floor still parks.
          if (anyMoving() || anyStepping()) {
            lastStepScene.current = clock.sceneNow();
            sinceStep.current = 0;
            if (debug) publishReadingsRef.current();
            frame.current = requestAnimationFrame(loop);
            return;
          }
        }
        // Parked, not idling: nothing to recompute until input or data wakes it.
        stop();
        if (debug) publishReadingsRef.current();
        return;
      }


      const elapsed = previous === null ? 1000 / rate : now - previous;
      sinceStep.current += elapsed;
      const interval = 1000 / rate;
      // Two ways to owe a repaint, because frame time and scene time are no longer the
      // same question. The tier still bounds how often the floor is redrawn in wall
      // time; the second clause is what makes "advance the clock, pump one frame"
      // deterministic (criterion 4) instead of depending on where the tier's
      // accumulator happened to be. A frozen clock satisfies neither clause by itself,
      // and when the first fires it rewrites the identical values.
      const sceneAt = clock.sceneNow();
      const scenePast = lastStepScene.current;
      if (sinceStep.current >= interval || scenePast === null || Math.abs(sceneAt - scenePast) >= interval) {
        lastStepScene.current = sceneAt;
        step();
        sinceStep.current = 0;
      }
      if (debug) publishReadingsRef.current();
      frame.current = requestAnimationFrame(loop);
    },
    [anyMoving, anyStepping, clock, debug, reducedMotion, step, stop],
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

  /**
   * The handover is the moment to draw, and the ONLY one for most bodies.
   *
   * `cellRef` is gated on the published `drawnAnimations`, so a cell arrives one
   * render AFTER the layout effect's `paint()` has already run and found nothing
   * registered. Nothing else repaints it: `syncDraws` repaints only from a probe it
   * schedules, and it schedules none for a sheet already in the shared size cache —
   * which is every body after the first on that sheet. Under reduced motion no frame
   * ever runs either, so without this such a body would draw `SheetSprite`'s bare
   * aspect-ratio box for ever (criterion 6 wants frame 0 of its mapped animation,
   * with zero `requestAnimationFrame` calls — which is exactly what painting here
   * gives, and why this must not branch on `reducedMotion`).
   */
  const registerCell = useCallback((id: string, element: HTMLElement | null) => {
    if (element === null) {
      cells.current.delete(id);
      return;
    }
    cells.current.set(id, element);
    paintRef.current();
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
    const at = clock.sceneNow();
    const grid = layout.walkGrid;

    for (const agent of agents) {
      const existing = bodies.current.get(agent.id);
      if (!existing) {
        const walksIn = !first && !reducedMotion;
        const start = walksIn ? door : agent.desk;
        // `recall`, not a fresh object: a floor remounted mid-walk gets back the walk
        // it was already walking, which is criterion 2. `first` is true again on a
        // remount, so the init below would otherwise park every body at its desk.
        const body = clock.recall<BodyMotion>(bodyKey(agent.id), () => ({
          agent,
          segment: retarget(null, agent.desk, at, grid, agent.desk, start),
          phase: walksIn ? "in" : null,
          // The bundle's own fallback direction, so a body that has never walked
          // asks for a pose the bundle draws rather than one it substitutes.
          facing: HIVE_INITIAL_FACING,
        }));
        body.agent = agent;
        bodies.current.set(agent.id, body);
        continue;
      }
      existing.agent = agent;
      // Read BEFORE the phase changes: `elapsedFor` scales a walk-out's elapsed, so a
      // body asked where it stands after its phase has been cleared answers wrongly.
      const standing = poseFor(existing, at, grid).tile;
      // The run came back before its character reached the door.
      if (existing.phase === "out") existing.phase = null;
      const atDesk =
        Math.abs(standing.x - agent.desk.x) < AT_DESK_TILES &&
        Math.abs(standing.y - agent.desk.y) < AT_DESK_TILES;
      if (existing.phase === null && !atDesk) {
        if (reducedMotion) {
          existing.segment = retarget(null, agent.desk, at, grid, agent.desk, agent.desk);
        } else {
          // `from` is where the body STANDS, never the desk and never the door: a
          // run that came back mid-walk-out carries on from there (spec R5 risk 8).
          existing.segment = retarget(existing.segment, agent.desk, at, grid, agent.desk, standing);
          existing.phase = "in";
        }
      }
    }

    for (const [id, body] of [...bodies.current]) {
      if (live.has(id) || body.phase === "out") continue;
      if (reducedMotion) {
        bodies.current.delete(id);
        clock.forget(bodyKey(id));
        continue;
      }
      const standing = poseFor(body, at, grid).tile;
      body.phase = "out";
      body.segment = retarget(body.segment, door, at, grid, body.agent.desk, standing);
    }

    // A run that disappeared while the floor was UNMOUNTED left no body behind to
    // forget its key, so the sweep is owed as well as the delete (spec D-4). One
    // owner for `body:` keys, here: the flyer sweep in `HiveCssFloor` is untouched.
    for (const key of clock.ledgerKeys()) {
      if (!key.startsWith(BODY_KEY_PREFIX)) continue;
      if (!bodies.current.has(key.slice(BODY_KEY_PREFIX.length))) clock.forget(key);
    }

    // Every body whose walk was just (re)assigned faces its first leg before the
    // paint below, so an arriving body is never drawn facing the fallback for a frame.
    for (const body of bodies.current.values()) {
      if (body.phase !== null) faceAlongLeg(body, legFor(body, at));
    }
    syncDraws();
    paint();
    publishPhases();
    publishFacing();
    publishDeparting();
    if (debug) publishReadingsRef.current();
    // Not `changed`: a body appearing at its desk changes the floor and leaves
    // nothing for a frame to recompute, and waking to discover that is one frame
    // spent on every poll. The two questions a frame can answer are whether
    // anything is walking and whether anything is stepping (D6).
    if (anyMoving() || anyStepping()) wake();
  }, [
    agents,
    anyMoving,
    anyStepping,
    clock,
    debug,
    layout,
    paint,
    publishDeparting,
    publishFacing,
    publishPhases,
    reducedMotion,
    syncDraws,
    wake,
  ]);

  // Rendered, not published: the same `poseFor` the paint above writes, read at the
  // instant React is rendering. `bodies.current` is empty on the render that first
  // mounts a body — the layout effect has not diffed yet — and that effect's own
  // publishes re-render the floor with the poses in hand (spec C-6, criterion 2).
  const renderScene = clock.sceneNow();
  let poses = NO_POSES;
  if (bodies.current.size > 0) {
    const next: Record<string, FloorBodyPose> = {};
    for (const [id, body] of bodies.current) {
      const pose = poseFor(body, renderScene, layout.walkGrid);
      next[id] = {
        ...tilePercent(pose.tile, map),
        // Negative, so the bob RESUMES mid-cycle instead of starting over; `null`
        // where the body stands still and the bob is not running (design D3/D4).
        bobDelayMs: pose.walking ? -(pose.walkElapsedMs % BOB_CYCLE_MS) : null,
      };
    }
    poses = next;
  }

  return {
    departing,
    phases,
    facing,
    drawnAnimations,
    poses,
    registerBody,
    registerCell,
    registerScene,
    readings: debug ? readings : null,
  };
}
