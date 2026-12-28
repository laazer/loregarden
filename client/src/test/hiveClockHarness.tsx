import type { ReactNode } from "react";

import { HiveClockProvider } from "../components/dashboard/hive/HiveClock";
import type { Clock } from "../lib/wallClock";

/**
 * The provider every Hive floor and map needs, on the real clock: jest's fake timers fake
 * `Date.now` too. Pass `clock` to drive scene time by hand — which is how a choreography test
 * tells a stranded frame from a correct one, since advancing timers only re-proves the timer.
 */
export function HiveClockHarness({ children, clock }: { children?: ReactNode; clock?: Clock }) {
  return (
    <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="test">
      {children}
    </HiveClockProvider>
  );
}

/** A clock a test moves by hand. `at` is epoch ms; scene time follows it at speed 1. */
export function manualClock(startMs: number): Clock & { set(ms: number): void; advance(ms: number): void } {
  let at = startMs;
  return {
    now: () => at,
    set: (ms: number) => {
      at = ms;
    },
    advance: (ms: number) => {
      at += ms;
    },
  };
}
