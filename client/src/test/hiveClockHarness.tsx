import type { ReactNode } from "react";

import { HiveClockProvider } from "../components/dashboard/hive/HiveClock";

/** The provider every Hive floor and map needs, on the real clock: jest's fake timers fake `Date.now` too. */
export function HiveClockHarness({ children }: { children?: ReactNode }) {
  return (
    <HiveClockProvider speedMultiplier={1} timelineKey="test">
      {children}
    </HiveClockProvider>
  );
}
