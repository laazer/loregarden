import { createContext, useContext, useEffect, useMemo, useRef, type ReactNode } from "react";

import { SceneTimeline } from "../../../lib/hive/sceneTime";
import { wallClock, type Clock } from "../../../lib/wallClock";

export interface HiveClockProviderProps {
  clock?: Clock;
  speedMultiplier: number;
  /** A change starts a fresh motion ledger: every walk and flyer is first seen again. */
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

/**
 * The one clock the Hive floor draws from, and the ledger of when each motion began. Both
 * outlive the floor beneath it, so a floor remounted mid-walk resumes rather than restarts.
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
  const timelineRef = useRef<SceneTimeline | null>(null);
  timelineRef.current ??= new SceneTimeline(clock.now(), tabHidden() ? 0 : speedMultiplier);
  const ledgerRef = useRef({
    key: timelineKey,
    entries: new Map<string, unknown>(),
  });
  if (ledgerRef.current.key !== timelineKey) {
    ledgerRef.current = { key: timelineKey, entries: new Map() };
  }

  useEffect(() => {
    const retime = () => {
      timelineRef.current?.setRate(clockRef.current.now(), tabHidden() ? 0 : speedRef.current);
    };
    retime();
    document.addEventListener("visibilitychange", retime);
    return () => document.removeEventListener("visibilitychange", retime);
  }, [speedMultiplier]);

  const value = useMemo<HiveClockValue>(() => {
    const recall = <T,>(key: string, init: () => T): T => {
      const entries = ledgerRef.current.entries;
      if (!entries.has(key)) entries.set(key, init());
      return entries.get(key) as T;
    };
    return {
      now: () => clockRef.current.now(),
      sceneNow: () => timelineRef.current!.at(clockRef.current.now()),
      firstSeen: (key, init) => recall(key, () => init),
      recall,
      store: (key, entry) => {
        ledgerRef.current.entries.set(key, entry);
      },
      forget: (key) => {
        ledgerRef.current.entries.delete(key);
      },
      ledgerKeys: () => [...ledgerRef.current.entries.keys()],
    };
  }, []);

  return <HiveClockContext.Provider value={value}>{children}</HiveClockContext.Provider>;
}

export function useHiveClock(): HiveClockValue {
  const value = useContext(HiveClockContext);
  if (!value) throw new Error("useHiveClock must be called inside a HiveClockProvider");
  return value;
}
