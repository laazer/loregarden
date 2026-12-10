// UX-4's floating half, at the sizes where the empty case meets it.
//
// UX-4 requires a floating piece to be LISTED on `floatingKeys` and PLACED in
// the strip, with `bounds` widened to it: "never at the origin where it stacks
// invisibly under it". A name with no placement is that invisibility one step
// further on — lg-construction-view-2896 has the key and no geometry to draw it
// with, so the piece is absent from the drawing while the result claims it.
//
// The empty half of UX-4 (an empty piece set, a root with no children) and this
// floating half are independent claims about the same call, and a result that
// satisfies one by discarding the other satisfies neither. Both sizes below
// reach the same code path, so this is one class and not two rows: a structure
// with nothing to draw (one frame root, no children) and a piece set with no
// structure at all (every piece floats).
import { buildConstructionGrammar, layoutConstruction } from "../index";
import { piece } from "./pieceFactory";
import { numbersOf } from "./layoutHelpers";

describe("UX-4 — the floating strip survives an empty structure", () => {
  it("places every floating piece it lists, at both sizes where the structure is empty", () => {
    const unplaced: string[] = [];

    // Size 1: a root whose only child floats. `parent_missing` is the ordinary
    // transport defect, and the piece set is NOT empty, so UX-4's floating half
    // applies in full.
    const oneFloating = buildConstructionGrammar({
      pieces: [
        piece({ pieceKey: "r", label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
        piece({ pieceKey: "lost", label: "Lost", ticketExternalId: "lost", parentKey: "gone" }),
      ],
      rootKey: "r",
    });
    expect(oneFloating.floatingKeys).toEqual(["lost"]);

    // Size 2: every piece floats, so there is no structure at all — which is
    // not "a root with no children" either.
    const allFloating = buildConstructionGrammar({
      pieces: [
        piece({ pieceKey: "a", label: "A", ticketExternalId: "a", parentKey: "gone" }),
        piece({ pieceKey: "b", label: "B", ticketExternalId: "b", parentKey: "gone" }),
      ],
      rootKey: null,
    });
    expect(allFloating.floatingKeys).toEqual(["a", "b"]);

    for (const [size, grammar] of [
      ["root whose only child floats", oneFloating],
      ["every piece floats", allFloating],
    ] as const) {
      const laid = layoutConstruction(grammar);

      // The names are carried: this is the half that already holds.
      expect(laid.floatingKeys).toEqual([...grammar.floatingKeys]);

      for (const key of laid.floatingKeys) {
        const placement = laid.byKey.get(key);
        if (placement === undefined) {
          unplaced.push(`${size}: ${key} is on floatingKeys with no placement`);
          continue;
        }
        // The strip begins beyond the root frame's far edge, FRAME_SIDE +
        // FLOAT_GAP = 17, so the piece cannot be drawn under the structure.
        if (placement.position.x < 17) {
          unplaced.push(`${size}: ${key} placed at x=${placement.position.x}, inside the frame`);
        }
      }

      // `bounds` widens to the strip, so -2896 has a box the piece fits in.
      if (!(laid.bounds.width > 0)) {
        unplaced.push(`${size}: bounds.width is ${laid.bounds.width}, so the strip is not in it`);
      }

      // Totality is not traded away for either half.
      for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
    }

    expect(unplaced).toEqual([]);
  });
});
