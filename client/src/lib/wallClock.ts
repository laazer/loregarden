/** Wall-clock source in epoch ms. The Hive floor reads time only through one of these. */
export interface Clock {
  now(): number;
}

/** The production clock. It lives outside `lib/hive` so the Hive dirs never read the wall clock themselves. */
export const wallClock: Clock = {
  now: () => Date.now(),
};
