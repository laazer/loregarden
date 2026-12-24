// kept-for: lg-hive-office-2869 - test-design typed stub; wired in implement stage
import type { ReactNode } from "react";

import type { Clock } from "../../../lib/wallClock";

export interface HiveClockProviderProps {
  clock?: Clock;
  speedMultiplier: number;
  timelineKey: string;
  children?: ReactNode;
}

export interface HiveClockValue {
  now(): number;
  sceneNow(): number;
  firstSeen(key: string, init: number): number;
}

export function HiveClockProvider(_props: HiveClockProviderProps): ReactNode {
  throw new Error("HiveClock: provider not implemented (lg-hive-office-2869)");
}

export function useHiveClock(): HiveClockValue {
  throw new Error("HiveClock: hook not implemented (lg-hive-office-2869)");
}
