/**
 * No duration this board renders carries a full unit — AC11 of lg-carry-product-3560.
 *
 * The defect is one arithmetic shape: take the larger unit with `Math.floor` and
 * its remainder with `Math.round`, and the two disagree about the same input.
 * `Math.round(3570 / 60)` is 60, so `formatWaitSpan(3570)` said "60m" — an hour
 * written as a minute count — and `formatDuration(7170)` said "1h 60m".
 * `lib/duration.ts` already carries the fix and says why in its own docstring:
 * it rounds *before* splitting, after a genuine 119.7s run rendered as "1m 60s".
 *
 * This is a property test rather than a boundary table because the carry is not
 * a handful of cases: it is every input whose remainder rounds up across the
 * unit, which is half of every minute boundary and half of every hour boundary.
 * A table passes while the next such input, added by nobody, still carries. The
 * reported cases (3570, 3599, 3600, 3630, 7170, 7199, 10770) are inside the
 * sweep, not beside it.
 *
 * The other client formatters were read for this census and are not in the class
 * — `chatWait.ts:17`, `lib/duration.ts:12`, `hive/floorText.ts:80`,
 * `QueueHistoryRail.tsx:40`, `QueueHistoricalAnalytics.tsx:126` and
 * `studio/GateCommandList.tsx:26` floor both units or render no hour at all, and
 * `MachineAttention.tsx:22` renders decimal hours and cannot carry.
 */

import { formatWaitSpan } from '../queueCapacityWait';
import { formatDuration } from '../queueRunFormat';

const FORMATTERS: ReadonlyArray<readonly [string, (seconds: number) => string]> = [
  ['queueCapacityWait.formatWaitSpan', formatWaitSpan],
  ['queueRunFormat.formatDuration', formatDuration],
];

/** Every number the rendered string states, with the unit it was stated in. */
function components(rendered: string): Array<{ value: number; unit: string }> {
  return [...rendered.matchAll(/(\d+(?:\.\d+)?)\s*([hms])/g)].map((match) => ({
    value: Number(match[1]),
    unit: match[2],
  }));
}

/**
 * A deterministic sweep, not `Math.random`: a property test that picks new
 * inputs on every run reports a different failure to whoever reads the CI log
 * than the one the author saw. The seed is fixed and the case is printed.
 */
function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    // mulberry32 — one multiply-xorshift, enough spread for a 1-D sweep.
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** The whole space each formatter is asked about, generated rather than listed. */
function* durationSpace(): Generator<number> {
  // Every whole second through four hours: every minute and hour boundary, and
  // both sides of each, without anybody choosing which ones matter.
  for (let seconds = 0; seconds <= 4 * 3600; seconds += 1) yield seconds;
  // Fractions, because a measured elapsed time is not an integer, and the
  // "1m 60s" this shape first produced came from 119.7.
  for (let seconds = 0; seconds <= 4 * 3600; seconds += 1) {
    yield seconds + 0.5;
    yield seconds + 0.7;
  }
  // And out past the observed maximum (5,415s) into the range a stalled lease
  // reaches, sampled deterministically.
  const random = seeded(0x3560);
  for (let draw = 0; draw < 20000; draw += 1) yield random() * 100 * 3600;
}

describe.each(FORMATTERS)('%s never renders a full unit', (_name, format) => {
  it('states no minute or second component of 60 or more, over the whole space', () => {
    const carries: Array<{ seconds: number; rendered: string }> = [];
    for (const seconds of durationSpace()) {
      const rendered = format(seconds);
      for (const { value, unit } of components(rendered)) {
        if (unit !== 'h' && value >= 60) {
          carries.push({ seconds, rendered });
          break;
        }
      }
      if (carries.length >= 5) break;
    }

    expect(carries).toEqual([]);
  });

  it('states a number for every input, so the sweep above is checking something', () => {
    // A formatter that returned "" would pass the property vacuously.
    for (const seconds of [0, 1, 59, 60, 3599, 3600, 7200, 86400]) {
      expect(components(format(seconds)).length).toBeGreaterThan(0);
    }
  });

  it('carries no unit on the cases the criterion names', () => {
    // The reported cases, asserted by name as well as inside the sweep: when
    // this file fails, the first line of the report should be recognisable.
    for (const seconds of [3570, 3599, 3600, 3630, 7170, 7199, 10770]) {
      const rendered = format(seconds);
      expect({ seconds, rendered }).toEqual({
        seconds,
        rendered: expect.not.stringMatching(/\b(?:[6-9]\d|\d{3,})\s*[ms]/),
      });
    }
  });
});

describe('the rendered value stays faithful to the input', () => {
  it.each(FORMATTERS)('%s rounds rather than truncating a unit away', (_name, format) => {
    // The cheap way to satisfy the property is to clamp 60 to 59, which would
    // render 3600s as "59m". Re-reading the components back must land within
    // half of the coarsest unit the string states.
    for (const seconds of [0, 30, 59.5, 60, 3570, 3600, 3630, 7170, 10770, 86400]) {
      const parsed = components(format(seconds)).reduce(
        (total, { value, unit }) =>
          total + value * (unit === 'h' ? 3600 : unit === 'm' ? 60 : 1),
        0,
      );
      const coarsest = /h/.test(format(seconds)) ? 3600 : /m/.test(format(seconds)) ? 60 : 1;
      expect(Math.abs(parsed - seconds)).toBeLessThanOrEqual(coarsest / 2);
    }
  });
});
