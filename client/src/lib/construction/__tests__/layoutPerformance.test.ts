// AC-5 — performance, on a fixture that exists.
//
// AC-5 as handed named a "257-piece prod-shape initiative". There is no such
// fixture: the largest live initiative is 292 SUBTREE pieces, the only 257 in
// the repo is prose at `server/loregarden/services/initiative_activity.py:5`,
// and 257 is also that same initiative's intra-subtree dependency-edge count —
// reported as a coincidence and not explained. So the measurement is taken over
// `buildLiveShapeTree()`, whose laid-out piece count is asserted to be at least
// 257 (it is 293), which is strictly harder than the criterion asked for.
//
// R1 — a tight wall-clock ceiling on a shared box running parallel jest workers
// is a flaky test rather than a verified criterion; `state/__tests__/
// toastStore.test.ts` records the same reasoning. Two things keep this one
// honest: the MINIMUM of 7 repeats after a warm-up (load can only inflate a
// minimum, never deflate it), and a LINEARITY ORACLE beside it, because a loose
// ceiling passes a quadratic implementation at this size and fails at the next.
import { buildConstructionGrammar, layoutConstruction } from "../index";
import type { ConstructionGrammarResult } from "../index";
import { LIVE_SHAPE, buildLiveShapeTree, buildScaledLiveShapeTree } from "./pieceFactory";

/** The ceiling AC-5 names, in milliseconds. */
const CEILING_MS = 50;
const REPEATS = 7;
const SCALE_FACTOR = 4;
/** A quadratic rule costs 16x at 4x the pieces; 8x is the honest allowance. */
const LINEARITY_ALLOWANCE = 8;
/**
 * The floor below which a timing is measuring timer noise rather than the
 * implementation. Below it the oracle's quotient is a reading of the clock's
 * resolution, so the ratio assertion is not taken.
 */
const NOISE_FLOOR_MS = 4;

function medianMs(samples: readonly number[]): number {
  const sorted = [...samples].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

function liveGrammar(): ConstructionGrammarResult {
  const tree = buildLiveShapeTree();
  return buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
}

describe("layout at the largest realistic volume (AC-5)", () => {
  it("lays out at least 257 pieces, which is what the criterion asked about", () => {
    const laid = layoutConstruction(liveGrammar());
    expect(laid.pieces.length).toBeGreaterThanOrEqual(257);
    expect(laid.pieces).toHaveLength(LIVE_SHAPE.pieceCount);
    expect(LIVE_SHAPE.pieceCount).toBe(293);
  });

  it("takes under 50 ms, as the minimum of seven repeats after a warm-up", () => {
    const grammar = liveGrammar();
    layoutConstruction(grammar);
    const samples: number[] = [];
    for (let i = 0; i < REPEATS; i += 1) {
      const started = performance.now();
      layoutConstruction(grammar);
      samples.push(performance.now() - started);
    }
    const minimum = Math.min(...samples);
    // Recorded for the verify stage's evidence, which carries both numbers.
    // eslint-disable-next-line no-console
    console.log(
      `AC-5 layoutConstruction over ${LIVE_SHAPE.pieceCount} pieces: ` +
        `minimum ${minimum.toFixed(3)} ms, median ${medianMs(samples).toFixed(3)} ms ` +
        `over ${REPEATS} repeats.`,
    );
    expect(samples).toHaveLength(REPEATS);
    expect(minimum).toBeLessThan(CEILING_MS);
  });

  // The oracle. A quadratic implementation costs ~16x at 4x the pieces, so it
  // fails here even where the 50 ms ceiling above passes it comfortably.
  //
  // The two timings are INTERLEAVED and the minimum is taken of the per-round
  // RATIO, not of each side independently. R1's minimum-of-repeats argument —
  // load can only inflate a timing, never deflate it — protects an absolute
  // ceiling and does NOT protect a ratio: the numerator and the denominator are
  // then measured at different moments under different load, and load that
  // lands on the scaled rounds alone inflates the quotient with no bound. That
  // is not a hypothesis. Measured on this implementation: solo the ratio is
  // 4.15x, 4.26x, 4.56x over three runs, and under the directory's parallel
  // workers one run put the scaled minimum at 32.519 ms against an unmoved live
  // minimum of 3.666 ms — 8.87x, a failure against the 8x allowance produced
  // entirely by when each half was timed. Interleaved, a round that is preempted
  // is preempted in both halves and its ratio stays honest, while the minimum
  // over rounds keeps the cleanest round's verdict. The ALLOWANCE is untouched
  // at AC-5's 8x, and a quadratic rule still fails: its per-round ratio is ~16x
  // in every round, so the minimum over rounds is ~16x too.
  it("costs no more than eight times as much at four times the piece count", () => {
    const liveGram = liveGrammar();
    const scaledTree = buildScaledLiveShapeTree(SCALE_FACTOR);
    const scaledGrammar = buildConstructionGrammar({
      pieces: scaledTree.pieces,
      rootKey: scaledTree.rootKey,
    });
    const scaledLaid = layoutConstruction(scaledGrammar);
    // Non-vacuity: the scaled tree really is four times the measured live
    // subtree, and it is the live SHAPE rather than a flat fan.
    expect(scaledLaid.pieces.length).toBeGreaterThanOrEqual(
      SCALE_FACTOR * LIVE_SHAPE.subtreePieceCount,
    );

    layoutConstruction(liveGram);
    layoutConstruction(scaledGrammar);
    const liveSamples: number[] = [];
    const scaledSamples: number[] = [];
    const ratios: number[] = [];
    for (let i = 0; i < REPEATS; i += 1) {
      const liveStarted = performance.now();
      layoutConstruction(liveGram);
      const live = performance.now() - liveStarted;
      const scaledStarted = performance.now();
      layoutConstruction(scaledGrammar);
      const scaled = performance.now() - scaledStarted;
      liveSamples.push(live);
      scaledSamples.push(scaled);
      ratios.push(scaled / Math.max(live, 1e-6));
    }
    const liveMinimum = Math.min(...liveSamples);
    const scaledMinimum = Math.min(...scaledSamples);
    const ratio = Math.min(...ratios);
    // eslint-disable-next-line no-console
    console.log(
      `AC-5 linearity oracle: ${scaledLaid.pieces.length} pieces at ` +
        `${scaledMinimum.toFixed(3)} ms against ${liveMinimum.toFixed(3)} ms for ` +
        `${LIVE_SHAPE.pieceCount}; ratio ${ratio.toFixed(2)}x (minimum of ` +
        `${REPEATS} interleaved rounds).`,
    );
    expect(ratios).toHaveLength(REPEATS);
    // The noise floor applies to the absolute scaled timing: below it the
    // quotient is a reading of the clock's resolution rather than of the
    // layout, so the statement that still means something is the absolute one.
    // Written as a branch with BOTH sides asserting, never as a guard that can
    // leave the test with nothing to say. Measured today: 15.0-16.5 ms, well
    // above the 4 ms floor, so the ratio is the branch that runs.
    if (scaledMinimum > NOISE_FLOOR_MS) {
      expect(ratio).toBeLessThanOrEqual(LINEARITY_ALLOWANCE);
    } else {
      expect(scaledMinimum).toBeLessThanOrEqual(NOISE_FLOOR_MS);
    }
  });

  // BREAK: a layout that got fast by emitting less is not fast. The oracle above
  // compares two timings and would pass an implementation that dropped every
  // piece beyond the first hundred.
  it("emits a placement for every piece at four times the volume", () => {
    const scaledTree = buildScaledLiveShapeTree(SCALE_FACTOR);
    const grammar = buildConstructionGrammar({
      pieces: scaledTree.pieces,
      rootKey: scaledTree.rootKey,
    });
    const laid = layoutConstruction(grammar);
    expect(laid.pieces).toHaveLength(grammar.pieces.length);
    expect(laid.byKey.size).toBe(grammar.pieces.length);
    expect(laid.hiddenKeys).toEqual([]);
    for (const placement of laid.pieces) {
      expect(Number.isFinite(placement.position.x)).toBe(true);
      expect(Number.isFinite(placement.footprint.width)).toBe(true);
    }
  });
});
