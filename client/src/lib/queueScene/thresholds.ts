// kept-for: lg-hive-office-2782 - Machine page queue strip consumes queueScene thresholds
/** Stubbed for test-design; implement stage supplies measured values and docblocks (spec R6). */
export const GROWING_HEAD_WAIT_SECONDS = -1;
export const STALLED_HEAD_WAIT_SECONDS = -1;
export const OVERDUE_ITEM_WAIT_SECONDS = -1;
export const FULL_AT_FREE_SLOTS = -1;
export const DEPENDENCY_ITEMS_SHOWN = -1;

export const MEASURED_PEAKS = {
  laneWaiting: -1,
  capacityWaiting: -1,
  capacityHeld: -1,
  merge: -1,
  runs: -1,
  approvals: -1,
  dependencyWaits: -1,
} as const;
