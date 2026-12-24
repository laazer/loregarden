// kept-for: lg-hive-office-2782 - Machine page queue strip consumes queueScene thresholds
/**
 * The only place the queue scene's numbers live.
 *
 * Every wait threshold comes from one measurement: host-capacity waits over the
 * 14 days to 2026-11-23 (init-hive-office-6 plan, "Queue sizes to design for"),
 * whose mean was 56 minutes and longest 201. The model holds no previous
 * reading, so these are single-reading rules on how long something has waited,
 * not trends. Deliberately not shared with `machineAttention.ts`, which answers
 * a different question (what needs a person).
 */

/**
 * A queue whose head has waited at least the mean capacity wait (56 min,
 * measured 2026-11-23) is growing: its head is older than the average claim.
 */
export const GROWING_HEAD_WAIT_SECONDS = 56 * 60;

/**
 * A queue whose head has waited at least the longest capacity wait on record
 * (201 min, measured 2026-11-23) is stalled: nothing measured waited longer.
 */
export const STALLED_HEAD_WAIT_SECONDS = 201 * 60;

/**
 * An item that has waited at least the longest capacity wait on record (201 min,
 * measured 2026-11-23) is overdue.
 */
export const OVERDUE_ITEM_WAIT_SECONDS = 201 * 60;

/**
 * Full means no free slot of the queue's own capacity (lanes, merge slot, lease
 * slots). Not a machine-load threshold: load is `scene.machine`, never a state.
 */
export const FULL_AT_FREE_SLOTS = 0;

/**
 * How many blocker rows the dependency-waits queue lists; the rest are counted
 * in `itemsTruncated`. A display cap, not a measurement.
 */
export const DEPENDENCY_ITEMS_SHOWN = 10;

/**
 * Largest depth each queue reached over the 14 days to 2026-11-24 (live database,
 * init-hive-office-6 plan, "Queue sizes to design for"). A depth above its peak
 * is overflowing: more than anything measured. `capacityHeld` and `runs` are
 * test magnitudes only, since held is bounded by capacity. On 2026-12-23 the live
 * database held 1108 dependency edges, so dependency waits overflow today: that
 * is the honest reading, not a bug.
 */
export const MEASURED_PEAKS = {
  laneWaiting: 2,
  capacityWaiting: 13,
  capacityHeld: 9,
  merge: 5,
  runs: 8,
  approvals: 14,
  dependencyWaits: 625,
} as const;
