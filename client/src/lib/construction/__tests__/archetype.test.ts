// AC-1a — `childFrame(parent, anchor, archetype)`: the one expression an
// archetype replaces, and the three branches it replaces it with.
//
// This file is the whole of AC-1a's unit and property half. Everything here is
// a function of `(parent, anchor, archetype)` and nothing else, which is the
// first of the three constraints the spec makes AC-1 true by: no depth, no
// sibling, no child count, no volume.
//
// WHY THE PINNED CASE IS NOT ENOUGH, and what each extra row kills. The
// criterion's pinned case is `{x: 0, y: 0, side: 16}` with `{u: 0.25, v: 0.75}`.
// At that parent an implementation that drops `parent.x`/`parent.y` entirely is
// indistinguishable from the correct one, because both are zero; so every
// branch is pinned a second time at a NON-ZERO origin. Likewise `u = 0.25` sits
// on bridge's near bank, so the far bank and the `u = 0.5` boundary itself are
// pinned separately — `<` against `<=` is the single cheapest wrong character
// in the whole module.
//
// NO RUNTIME-BUILT TEST NAMES: `layoutStability.property.test.ts:14-19` records
// the criterion gate reporting four such names `not found` on this very
// directory, and AC-1c states the rule as a grep over the changed test files,
// so the parameterising helper's spelling appears nowhere here — comments
// included. Every `it` name below is a literal and every loop is in a body.
import { childFrame } from "../archetype";
import { buildConstructionGrammar, layoutConstruction } from "../index";
import { buildLiveShapeTree } from "./pieceFactory";
import { lcg } from "./layoutHelpers";

/**
 * The three archetypes Phase 2 ships, as the option values `layout.ts` takes.
 *
 * Spelled as string literals rather than imported from a vocabulary type, so
 * this file pins the WIRE spelling the `ConstructionLayoutOptions.archetype`
 * option accepts: a renamed exported union would still have to answer to
 * `"village" | "tower" | "bridge"` here.
 */
const ARCHETYPES = ["village", "tower", "bridge"] as const;

const SHRINK = 0.5;

interface Frame {
  x: number;
  y: number;
  side: number;
}

function spanOf(parentSide: number): number {
  return parentSide - parentSide * SHRINK;
}

describe("childFrame pins all three archetypes (AC-1a)", () => {
  it("places village, tower and bridge at the criterion's pinned numbers", () => {
    const parent: Frame = { x: 0, y: 0, side: 16 };
    const anchor = { u: 0.25, v: 0.75 };
    expect(childFrame(parent, anchor, "village")).toEqual({ x: 2, y: 6, side: 8 });
    expect(childFrame(parent, anchor, "tower")).toEqual({ x: 2, y: 8, side: 8 });
    expect(childFrame(parent, anchor, "bridge")).toEqual({ x: 0, y: 6, side: 8 });
  });

  it("puts bridge's other bank at parent.x + span for an anchor at or above 0.5", () => {
    const parent: Frame = { x: 0, y: 0, side: 16 };
    const span = spanOf(parent.side);
    expect(childFrame(parent, { u: 0.75, v: 0.75 }, "bridge")).toEqual({
      x: parent.x + span,
      y: 6,
      side: 8,
    });
    // The boundary itself, which is the one character `<` against `<=` changes:
    // exactly 0.5 is the FAR bank, and the largest value below it is the near
    // bank. A row at 0.75 alone passes under either spelling.
    expect(childFrame(parent, { u: 0.5, v: 0 }, "bridge").x).toBe(parent.x + span);
    expect(childFrame(parent, { u: 0.5 - Number.EPSILON, v: 0 }, "bridge").x).toBe(parent.x);
  });

  // BREAK: every number in the pinned case above is also produced by an
  // implementation that ignores `parent.x` and `parent.y`, because both are 0.
  // At a non-zero parent origin the three branches are pinned again, and the
  // offsets are the SAME offsets — only the origin moved.
  it("adds the parent's own origin to all three branches", () => {
    const parent: Frame = { x: 3, y: 5, side: 8 };
    const anchor = { u: 0.25, v: 0.75 };
    const span = spanOf(parent.side);
    expect(span).toBe(4);
    expect(childFrame(parent, anchor, "village")).toEqual({ x: 4, y: 8, side: 4 });
    expect(childFrame(parent, anchor, "tower")).toEqual({ x: 4, y: 9, side: 4 });
    expect(childFrame(parent, anchor, "bridge")).toEqual({ x: 3, y: 8, side: 4 });
  });

  // BREAK: a branch that read the wrong half of the anchor would still satisfy
  // containment and determinism. Tower's HORIZONTAL offset is still the child's
  // own `u` (the spec's words), and bridge's VERTICAL offset is still `v`.
  it("keeps tower's x on u and bridge's y on v", () => {
    const parent: Frame = { x: 0, y: 0, side: 16 };
    const low = childFrame(parent, { u: 0.1, v: 0.4 }, "tower");
    const high = childFrame(parent, { u: 0.9, v: 0.4 }, "tower");
    expect(low.x).not.toBe(high.x);
    // And y is the SAME for both: depth reads as a vertical step, not as v.
    expect(low.y).toBe(high.y);
    expect(low.y).toBe(spanOf(parent.side));

    const shallow = childFrame(parent, { u: 0.9, v: 0.1 }, "bridge");
    const deep = childFrame(parent, { u: 0.9, v: 0.9 }, "bridge");
    expect(shallow.y).not.toBe(deep.y);
    // And x is the SAME for both: the bank comes from u alone.
    expect(shallow.x).toBe(deep.x);
  });

  // BREAK: the three branches must not collapse into one. A `switch` whose
  // cases all fall through to today's expression passes every containment and
  // determinism row below.
  it("gives three different frames for one parent and one anchor", () => {
    const parent: Frame = { x: 0, y: 0, side: 16 };
    const anchor = { u: 0.25, v: 0.75 };
    const spellings = new Set(
      ARCHETYPES.map((archetype) => JSON.stringify(childFrame(parent, anchor, archetype))),
    );
    expect(spellings.size).toBe(3);
  });

  // BREAK: `side` is the one field no archetype may touch. A branch that
  // shrank differently would change the mass scale and nothing above says so.
  it("returns the same side under every archetype", () => {
    for (const parentSide of [16, 8, 4, 2, 1, 0]) {
      const parent: Frame = { x: 1, y: 2, side: parentSide };
      for (const archetype of ARCHETYPES) {
        const child = childFrame(parent, { u: 0.3, v: 0.7 }, archetype);
        expect({ parentSide, archetype, side: child.side }).toEqual({
          parentSide,
          archetype,
          side: parentSide * SHRINK,
        });
      }
    }
  });

  // AC-1a and the ticket's §9 — NO `depth` parameter. An unused parameter is
  // one a reviewer has to ask about, and a later archetype that needs depth
  // adds it with that archetype.
  it("takes exactly three parameters and names no depth", () => {
    expect(childFrame).toHaveLength(3);
    expect(childFrame.toString()).not.toMatch(/\bdepth\b/);
  });
});

describe("childFrame is contained, pure and deterministic (AC-1a)", () => {
  /** 400 generated (frame, anchor) pairs from one seeded LCG, per archetype. */
  function generatedCases(seed: number): { parent: Frame; anchor: { u: number; v: number } }[] {
    const rand = lcg(seed);
    return Array.from({ length: 400 }, () => ({
      parent: {
        x: rand() * 32 - 16,
        y: rand() * 32 - 16,
        side: rand() * 16,
      },
      anchor: { u: rand(), v: rand() },
    }));
  }

  // 7,200 cases checked in plain arithmetic and asserted once: seven
  // `expect(...).toEqual` per case cost 5.7s on a CI runner, over the per-test
  // ceiling. The violations list names seed, archetype, case and bound, which is
  // what the per-case objects were for.
  it("keeps the returned frame inside the parent frame, over generated frames", () => {
    const EPS = 1e-9;
    const violations: string[] = [];
    let checked = 0;
    for (const seed of [1, 2, 3, 5, 8, 13]) {
      for (const archetype of ARCHETYPES) {
        generatedCases(seed).forEach(({ parent, anchor }, index) => {
          const child = childFrame(parent, anchor, archetype);
          const span = spanOf(parent.side);
          // The containment the spec states: the origin lies in
          // [x, x+span] x [y, y+span] and `childSide = parent.side - span`.
          // The last two are the whole FRAME, which is what the span arithmetic
          // is for: the far edge never leaves the parent's far edge.
          const bounds: [string, boolean][] = [
            ["inX", child.x >= parent.x - EPS],
            ["inXMax", child.x <= parent.x + span + EPS],
            ["inY", child.y >= parent.y - EPS],
            ["inYMax", child.y <= parent.y + span + EPS],
            ["side", Math.abs(child.side - (parent.side - span)) < 5e-13],
            ["farX", child.x + child.side <= parent.x + parent.side + EPS],
            ["farY", child.y + child.side <= parent.y + parent.side + EPS],
          ];
          for (const [bound, held] of bounds) {
            if (!held) violations.push(`seed ${seed} ${archetype} case ${index}: ${bound}`);
          }
          checked += 1;
        });
      }
    }
    expect(violations).toEqual([]);
    expect(checked).toBe(400 * 6 * 3);
  });

  it("returns a byte-identical frame for two calls with the same arguments", () => {
    let checked = 0;
    for (const seed of [21, 34, 55]) {
      for (const archetype of ARCHETYPES) {
        for (const { parent, anchor } of generatedCases(seed)) {
          const first = JSON.stringify(childFrame(parent, anchor, archetype));
          const second = JSON.stringify(childFrame(parent, anchor, archetype));
          expect({ seed, archetype, first }).toEqual({ seed, archetype, first: second });
          checked += 1;
        }
      }
    }
    expect(checked).toBe(400 * 3 * 3);
  });

  // BREAK: "pure" is two claims, and determinism is only the first. A branch
  // that wrote its answer back onto the parent frame — the cheapest way to
  // carry a running offset — would return identical answers twice and still
  // corrupt the caller's frame for the next sibling.
  it("mutates neither the parent frame nor the anchor it was handed", () => {
    for (const archetype of ARCHETYPES) {
      const parent: Frame = { x: 1.5, y: 2.5, side: 12 };
      const anchor = { u: 0.33, v: 0.66 };
      const parentJson = JSON.stringify(parent);
      const anchorJson = JSON.stringify(anchor);
      childFrame(parent, anchor, archetype);
      childFrame(parent, anchor, archetype);
      expect({ archetype, json: JSON.stringify(parent) }).toEqual({ archetype, json: parentJson });
      expect({ archetype, json: JSON.stringify(anchor) }).toEqual({ archetype, json: anchorJson });
    }
  });

  // BREAK: the returned frame must not be a shared object either — handing the
  // same instance back twice makes a caller that stamps a support shift onto it
  // move every other piece, which is the exact defect AC-2 exists to forbid.
  it("returns a fresh object on every call", () => {
    for (const archetype of ARCHETYPES) {
      const parent: Frame = { x: 0, y: 0, side: 16 };
      const anchor = { u: 0.25, v: 0.75 };
      expect(childFrame(parent, anchor, archetype)).not.toBe(
        childFrame(parent, anchor, archetype),
      );
    }
  });

  // The degenerate parent: a zero-side frame has a zero span, so every branch
  // collapses onto the parent's own origin. Total rather than guarded.
  it("answers the parent's own origin for a zero-side parent frame", () => {
    for (const archetype of ARCHETYPES) {
      expect(childFrame({ x: 4, y: 7, side: 0 }, { u: 0.9, v: 0.9 }, archetype)).toEqual({
        x: 4,
        y: 7,
        side: 0,
      });
    }
  });

  // The anchor's own boundaries. `anchorOf` divides a uint32 by 2^32, so u and v
  // are in [0, 1) and 1 is never produced; both ends are pinned anyway, because
  // a later anchor change must not be able to leave the parent frame.
  it("stays inside the parent frame at both ends of the anchor range", () => {
    const parent: Frame = { x: 0, y: 0, side: 16 };
    const span = spanOf(parent.side);
    for (const archetype of ARCHETYPES) {
      const atZero = childFrame(parent, { u: 0, v: 0 }, archetype);
      const atOne = childFrame(parent, { u: 1, v: 1 }, archetype);
      for (const frame of [atZero, atOne]) {
        expect({ archetype, inside: frame.x >= 0 && frame.x <= span }).toEqual({
          archetype,
          inside: true,
        });
        expect({ archetype, inside: frame.y >= 0 && frame.y <= span }).toEqual({
          archetype,
          inside: true,
        });
      }
      // At the two ends every branch agrees, which is why neither end can
      // stand in for the bank boundary pinned above: village and tower read
      // `u * span` (0 and span), and bridge's two banks are those same two
      // numbers. The ends constrain containment; the boundary constrains the
      // comparison.
      expect({ archetype, x: atZero.x }).toEqual({ archetype, x: 0 });
      expect({ archetype, x: atOne.x }).toEqual({ archetype, x: span });
    }
  });
});

describe("village is the shipping default (AC-1a)", () => {
  function liveLayout(options?: { archetype: (typeof ARCHETYPES)[number] }) {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    return layoutConstruction(grammar, options);
  }

  it("draws the live shape identically with no archetype option and with village", () => {
    expect(JSON.stringify(liveLayout())).toBe(JSON.stringify(liveLayout({ archetype: "village" })));
  });

  /**
   * The HEAD `2b7c0ab2b` baseline, as a length and an FNV-1a 32 digest of the
   * emitted `pieces` array.
   *
   * MEASURED by running `layoutConstruction(liveGrammar())` at that commit,
   * before `archetype.ts` existed. AC-1a asks for "byte-identical to HEAD
   * 2b7c0ab2b on the live shape", and the existing suite passing unchanged is
   * the weaker half of that: every one of those rows is an inequality, a
   * containment or a count, and a village expression off by a factor of two
   * satisfies all of them. A digest is the only row here that an off-by-anything
   * cannot pass, which is why the number is carried rather than described.
   */
  const HEAD_PIECES_JSON_LENGTH = 58031;
  const HEAD_PIECES_FNV1A32 = "a8687cf5";

  it("reproduces HEAD 2b7c0ab2b's own bytes for the live shape under village", () => {
    const json = JSON.stringify(liveLayout({ archetype: "village" }).pieces);
    let hash = 2166136261;
    for (let i = 0; i < json.length; i += 1) {
      hash ^= json.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    expect(json.length).toBe(HEAD_PIECES_JSON_LENGTH);
    expect((hash >>> 0).toString(16)).toBe(HEAD_PIECES_FNV1A32);
  });

  // BREAK: the digest row above passes for an implementation that ignores the
  // `archetype` option altogether and always draws Village — which is exactly
  // the shape every "runs under all three archetypes" row in this directory
  // would also pass. So the option is asserted to CHANGE the drawing.
  it("draws tower and bridge differently from village on the live shape", () => {
    const spellings = ARCHETYPES.map((archetype) =>
      JSON.stringify(liveLayout({ archetype }).pieces),
    );
    expect(new Set(spellings).size).toBe(3);
  });

  // BREAK: an unknown archetype must not silently become Village. The option is
  // a closed vocabulary; a typo that draws the default is a drawing nobody
  // asked for and no row would notice.
  it("does not answer an unrecognised archetype with the village drawing", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const village = JSON.stringify(layoutConstruction(grammar, { archetype: "village" }).pieces);
    let answered: string | null = null;
    try {
      // @ts-expect-error - deliberately outside the option's union
      answered = JSON.stringify(layoutConstruction(grammar, { archetype: "castle" }).pieces);
    } catch {
      // Throwing is a legitimate answer for a closed vocabulary; what is not
      // legitimate is answering with the default drawing.
      answered = null;
    }
    if (answered !== null) expect(answered).not.toBe(village);
  });
});
