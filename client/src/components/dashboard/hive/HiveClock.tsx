import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  type ReactNode,
} from "react";

import { SceneTimeline } from "../../../lib/hive/sceneTime";
import { wallClock, type Clock } from "../../../lib/wallClock";

export interface HiveClockProviderProps {
  clock?: Clock;
  speedMultiplier: number;
  /**
   * Which timeline this is. It NAMES the scene clock and its motion ledger rather than
   * describing this component's lifetime: a different key is a different timeline, and
   * the same key is the same one — across an unmount (see `scenes` below).
   */
  timelineKey: string;
  children?: ReactNode;
}

export interface HiveClockValue {
  /** Wall time, epoch ms. */
  now(): number;
  /** Scene time, ms: advances at the speed multiplier while the tab is visible, not at all while it is hidden. */
  sceneNow(): number;
  /** The scene time `key` was first seen at, recording `init` if it never was. */
  firstSeen(key: string, init: number): number;
  /** The ledger entry for `key`, recording `init()` if there is none. */
  recall<T>(key: string, init: () => T): T;
  store<T>(key: string, value: T): void;
  /** Drop `key` from the ledger; the next `firstSeen`/`recall` starts it afresh. */
  forget(key: string): void;
  /** Read-only snapshot of keys currently held in the motion ledger. */
  ledgerKeys(): string[];
}

const HiveClockContext = createContext<HiveClockValue | null>(null);

function tabHidden(): boolean {
  return typeof document !== "undefined" && document.hidden;
}

/** One named timeline: its clock, its scene time, and the ledger of what began when. */
interface Scene {
  clock: Clock;
  timeline: SceneTimeline;
  entries: Map<string, unknown>;
  /** How many mounted providers are reading this scene. Only a 0 can be evicted. */
  holders: number;
}

/**
 * Every timeline that outlives its reader, by `timelineKey`, held at MODULE scope.
 *
 * `lg-hive-office-3540`. Holding the timeline in a ref made it the provider's own, and
 * `MachineFloorView` mounts the provider INSIDE the view — so a route change away from
 * the Machine page and back destroyed the scene clock and every `body:` entry with it.
 * On the way back `useFloorMotion` saw a first paint with nothing to recall and seated
 * every body at its desk: a run walking in jumped from mid-aisle to its chair in one
 * frame. Measured on the branch client at 1440x900 — `left: 12.4392%` before, `left:
 * 22.5%` and `data-at-desk="true"` on the first frame after.
 *
 * Keyed by the key alone, so two surfaces that name the same timeline share it and one
 * surface keeps its own across a remount. A provider handed a DIFFERENT `clock` object
 * under a key already held takes a fresh scene instead: the timeline is anchored to a
 * clock, so another clock is another timeline, and a test driving its own fake clock
 * must never inherit the last one's anchor.
 *
 * ## What may be dropped, and what may not
 *
 * `agents:<ticket id>` (`ArtifactPaneBody`) and the gallery's `<id>-<nonce>` are
 * GENERATED key families with no bound, so the registry needs a cap. The first cap this
 * ticket shipped evicted in insertion order and reinstated the very regression above: a
 * session that opened 32 tickets' Agents tabs dropped `machine-floor` FIRST — acquired
 * first, held all session, and the one surface criterion 11 is about.
 *
 * Two rules replace it, and the first is the one that matters:
 *
 *  - **A scene a mounted provider is reading is never evicted** (`holders > 0`). Age is
 *    the wrong question to ask about a surface that is on screen; "is anyone looking at
 *    it" is the right one. Raising the cap could not have fixed this, because the key
 *    family that fills it is unbounded.
 *  - Among the scenes nobody holds — exactly the set that exists so a remount can resume
 *    — the LEAST RECENTLY USED goes first. `retain` deletes before it sets, which moves
 *    a re-acquired key to the end of the `Map`'s iteration order, so the front of the
 *    map is genuinely the stalest rather than merely the first ever seen.
 *
 * The cap therefore bounds unreferenced scenes. More than `MAX_SCENES` mounted at once
 * is allowed to exceed it: dropping something being read is the defect, not the remedy.
 */
const MAX_SCENES = 32;
const scenes = new Map<string, Scene>();

/**
 * The scene for this key, or a fresh detached one — a READ of the registry, never a
 * write. Registering happens in `retain` below, from a layout effect, so that a render
 * React goes on to discard cannot evict a timeline that is still being watched.
 */
function sceneFor(timelineKey: string, clock: Clock, speedMultiplier: number): Scene {
  const held = scenes.get(timelineKey);
  if (held && held.clock === clock) return held;
  return {
    clock,
    timeline: new SceneTimeline(clock.now(), tabHidden() ? 0 : speedMultiplier),
    entries: new Map(),
    holders: 0,
  };
}

/** Drop unheld scenes, least recently used first, until the registry is back in its cap. */
function pruneScenes(): void {
  if (scenes.size <= MAX_SCENES) return;
  for (const [key, scene] of [...scenes]) {
    if (scenes.size <= MAX_SCENES) return;
    if (scene.holders === 0) scenes.delete(key);
  }
}

/** Register `scene` under `timelineKey` and count this provider as reading it. */
function retainScene(timelineKey: string, scene: Scene): void {
  scene.holders += 1;
  // Delete before set: `Map.set` on an existing key keeps its original place, so
  // without this a key re-acquired every day of a long session would still sit at the
  // front of the map and be evicted as though it had never been touched.
  scenes.delete(timelineKey);
  scenes.set(timelineKey, scene);
  pruneScenes();
}

/** This provider has gone; the scene stays, now evictable, so a remount can resume it. */
function releaseScene(scene: Scene): void {
  scene.holders = Math.max(0, scene.holders - 1);
  pruneScenes();
}

/**
 * Drop every held timeline.
 *
 * For tests only, and called from `src/test/setup.ts`'s `afterEach` rather than by any
 * one suite — the hazard belongs to the module, not to a case. Without it a file's
 * second test would inherit the first's scene time and its ledger of bodies, which is
 * the same reasoning the sprite-sheet size cache is cleared on.
 */
export function __resetHiveClocksForTest(): void {
  scenes.clear();
}

/**
 * The one clock the Hive floor draws from, and the ledger of when each motion began.
 *
 * Both outlive the floor beneath it, so a floor remounted mid-walk resumes rather than
 * restarts — and, since `lg-hive-office-3540`, both outlive THIS component too, because
 * the surfaces that mount it mount it inside themselves and a route change would
 * otherwise take the clock with the page. What they belong to is `timelineKey`; see
 * `scenes` above.
 */
export function HiveClockProvider({
  clock = wallClock,
  speedMultiplier,
  timelineKey,
  children,
}: HiveClockProviderProps): ReactNode {
  const clockRef = useRef(clock);
  clockRef.current = clock;
  const speedRef = useRef(speedMultiplier);
  speedRef.current = speedMultiplier;
  // Looked up once per (key, clock) and then HELD, so a sibling provider that names the
  // same timeline with a different clock cannot pull this one's scene out from under it
  // mid-life; it takes its own and this one keeps reading what it has always read.
  //
  // Lazily in a ref rather than in a `useState` initialiser or an effect, because
  // `useFloorMotion` reads `sceneNow()` during ITS render: the scene has to exist before
  // the first paint, not after the first effect. `sceneFor` only READS the registry, so
  // a render React discards leaves nothing behind.
  const sceneRef = useRef<{ key: string; scene: Scene } | null>(null);
  if (sceneRef.current === null || sceneRef.current.key !== timelineKey) {
    sceneRef.current = { key: timelineKey, scene: sceneFor(timelineKey, clock, speedMultiplier) };
  }
  const sceneNowRef = sceneRef;
  const scene = sceneRef.current.scene;

  // Registering and counting a reader are the writes, so they happen on COMMIT. While
  // this provider is mounted its scene cannot be evicted; when it unmounts the scene
  // stays behind, now evictable, which is what lets the next mount resume it.
  useLayoutEffect(() => {
    retainScene(timelineKey, scene);
    return () => releaseScene(scene);
  }, [scene, timelineKey]);

  useEffect(() => {
    const retime = () => {
      sceneNowRef.current?.scene.timeline.setRate(
        clockRef.current.now(),
        tabHidden() ? 0 : speedRef.current,
      );
    };
    retime();
    document.addEventListener("visibilitychange", retime);
    return () => document.removeEventListener("visibilitychange", retime);
  }, [speedMultiplier]);

  // Memoised once and reading through the ref, so the value's identity is stable for
  // the life of the provider even as `timelineKey` moves it from one scene to another:
  // `useFloorMotion` takes the whole clock and would rebuild its loop on a new object.
  const value = useMemo<HiveClockValue>(() => {
    const ledger = () => sceneNowRef.current!.scene.entries;
    const recall = <T,>(key: string, init: () => T): T => {
      const entries = ledger();
      if (!entries.has(key)) entries.set(key, init());
      return entries.get(key) as T;
    };
    return {
      now: () => clockRef.current.now(),
      sceneNow: () => sceneNowRef.current!.scene.timeline.at(clockRef.current.now()),
      firstSeen: (key, init) => recall(key, () => init),
      recall,
      store: (key, entry) => {
        ledger().set(key, entry);
      },
      forget: (key) => {
        ledger().delete(key);
      },
      ledgerKeys: () => [...ledger().keys()],
    };
  }, [sceneNowRef]);

  return <HiveClockContext.Provider value={value}>{children}</HiveClockContext.Provider>;
}

export function useHiveClock(): HiveClockValue {
  const value = useContext(HiveClockContext);
  if (!value) throw new Error("useHiveClock must be called inside a HiveClockProvider");
  return value;
}
