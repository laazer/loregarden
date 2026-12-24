// kept-for: lg-hive-office-2869 - test-design typed stub; wired in implement stage
/** Wall-clock source in epoch ms. The Hive floor reads time only through one of these. */
export interface Clock {
  now(): number;
}

export const wallClock: Clock = {
  now: () => {
    throw new Error("wallClock: not implemented (lg-hive-office-2869)");
  },
};
