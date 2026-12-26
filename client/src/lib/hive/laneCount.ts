/**
 * The ceiling on live runs the floor has to seat.
 *
 * `lane_count` is an operator setting, not a constant: the live value was 6 on
 * 2026-11-27, and raising it must not start dropping runs off the end of the
 * desk row. So the floor is built for the ceiling the server enforces,
 * `MAX_LANE_COUNT` in `server/loregarden/services/lane_count.py`, and
 * `__tests__/floorDesks.test.ts` reads that constant out of the Python source
 * and fails here when the two disagree.
 */
export const MAX_LANE_COUNT = 12;
