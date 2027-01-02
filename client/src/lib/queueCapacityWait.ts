/**
 * How the lane board words a run's wait for the machine.
 *
 * The vocabulary is borrowed from `DockerQueueBoard` — place in line, the likely
 * range, poll-stalled — rather than invented: the numbers come from the same
 * `_waiters`/`estimate_waits` on the server, so a second vocabulary would be the
 * only way the two tabs of the same page could disagree about one lease.
 *
 * Durations round to whole minutes. `formatDuration` renders 300s as "5m 0s",
 * and the seconds on a wait measured in tens of minutes are noise the operator
 * has to read past.
 */

import type { CapacityWait, CapacityWaiter } from './queueSocket';

/**
 * "45s", "5m", "1h 12m" — a wait, at the precision a wait is worth.
 *
 * Rounds to whole minutes *before* splitting off the hours, which is the same
 * fix `lib/duration.ts` carries and for the same reason. Flooring the hours and
 * rounding their remainder lets the two disagree about one input:
 * `Math.round(3570 / 60)` is 60, so 3570s read "60m" and 7170s read "1h 60m" —
 * an hour written as a minute count, on a surface whose whole job is telling an
 * operator how long a run has been parked.
 */
export function formatWaitSpan(seconds: number): string {
  const whole = Math.round(seconds);
  if (whole < 60) return `${whole}s`;
  const minutes = Math.round(whole / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  return mins ? `${hours}h ${mins}m` : `${hours}h`;
}

/** "1st", "2nd", "3rd", "9th" — the place, as a person says it. */
export function formatPlace(place: number): string {
  const tens = place % 100;
  if (tens >= 11 && tens <= 13) return `${place}th`;
  const suffix = { 1: 'st', 2: 'nd', 3: 'rd' }[place % 10] ?? 'th';
  return `${place}${suffix}`;
}

/**
 * "likely 9m–45m", or null when nothing on record can predict it.
 *
 * Null is "nothing on record can predict this", which the board renders as
 * unknown rather than substituting a constant — `run_duration_stats`' rule, and
 * the reason every estimate on this surface is nullable.
 */
export function formatLikelyRange(wait: CapacityWait): string | null {
  const { estimated_wait_low_seconds: low, estimated_wait_high_seconds: high } = wait;
  if (low === null || high === null) return null;
  // A range that rounds to nothing at both ends is the head of a line with room
  // for it. "likely 0s–0s" is arithmetic, not an answer — and `formatEstimate`
  // already words this case as `now` everywhere else on this board.
  if (high <= 0) return 'likely now';
  return `likely ${formatWaitSpan(low)}–${formatWaitSpan(high)}`;
}

/**
 * The lane card's line: `Waiting for the machine · 9th in line · likely 9m–45m`.
 *
 * Rendered in place of `elapsed`, in the same slot as the existing `repairing`
 * branch. A lane whose run is in the line has not been working for that time,
 * and saying "elapsed" there is what made a queued lane look like a busy one.
 */
export function describeLaneCapacityWait(wait: CapacityWait): string {
  const parts = ['Waiting for the machine', `${formatPlace(wait.place_in_line)} in line`];
  const range = formatLikelyRange(wait);
  if (range) parts.push(range);
  if (wait.poll_stalled) parts.push('not polling — may be dropped');
  return parts.join(' · ');
}

/**
 * A band row's line: place, how long, the forecast, and where it comes back.
 *
 * `no lane held` rather than slot 0 for a run that never had one, because the
 * operator's next question after "why is it not in a lane" is "where does it
 * come back", and a guess is worse than the admission.
 */
export function describeCapacityWaiter(waiter: CapacityWaiter): string {
  if (waiter.reclaiming) return 'Starting — taking a lane back';
  const parts = [
    `${formatPlace(waiter.place_in_line)} in line`,
    `waiting ${formatWaitSpan(waiter.waiting_seconds)}`,
  ];
  if (waiter.poll_stalled) {
    // Whether its polls stopped is the one thing age cannot say, so it replaces
    // the forecast rather than sitting beside it.
    parts.push('not polling — may be dropped');
  } else {
    parts.push(formatLikelyRange(waiter) ?? 'start time unknown');
  }
  parts.push(
    waiter.returns_to_slot === null
      ? 'no lane held'
      : `will return to slot ${waiter.returns_to_slot}`,
  );
  return parts.join(' · ');
}
