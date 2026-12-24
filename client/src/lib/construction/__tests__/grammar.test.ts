// R4–R8 — resolution, the flags lifecycle has no slot for, the four visual
// channels, floating/totality, and the emitted shape.
import {
  COLOR_SLOT_TOKENS,
  GRAMMAR_PROPERTY_KEYS,
  HELD_REASON_UNNAMED,
  LIFECYCLE_FILL_OPACITY,
  LIFECYCLE_ORDER,
  UNESTIMATED_VOLUME,
  UNLABELED_LABEL,
  buildConstructionGrammar,
  colorSlotForAssembly,
  resolutionOf,
} from "../index";
import type { ConstructionPiece } from "../index";
import type { StartHold } from "../../../api/types";
import { ALL_PENDING, IMPLEMENT_DONE, IMPLEMENT_RUNNING, piece } from "./pieceFactory";

function node(key: string, parentKey: string | null, extra: Partial<ConstructionPiece> = {}) {
  return piece({ pieceKey: key, parentKey, label: key, ticketExternalId: key, ...extra });
}

/**
 * A deep copy of the input, taken before the call so a mutation anywhere inside
 * it is visible. `structuredClone` is a node global that this suite's jsdom test
 * environment does not expose, and the input is plain JSON data, so a JSON
 * round-trip is the clone here rather than a second realm's global.
 */
function deepClone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const EXPECTED_KEYS = [
  "pieceKey",
  "ticketExternalId",
  "label",
  "parentKey",
  "assemblyKey",
  "depth",
  "volume",
  "volumeBasis",
  "countedLeafCount",
  "ownEstimateVolume",
  "expanded",
  "resolution",
  "lifecycle",
  "fillOpacity",
  "strokeOpacity",
  "outline",
  "fill",
  "colorSlot",
  "colorToken",
  "scaffold",
  "abandoned",
  "held",
  "heldReason",
  "floating",
  "floatingReason",
];

describe("resolution is understood-ness, never weight (AC-3, R4)", () => {
  // AC-R4.1 — the narrow signature is the structural guard. A later
  // convenience ("an assembly with children is more resolved") cannot be added
  // without changing this one line, which a reviewer can check by reading it.
  it("takes one argument and reads only three own fields", () => {
    expect(resolutionOf.length).toBe(1);
    expect(
      resolutionOf({ isConceptual: false, estimateLowCycles: null, estimateHighCycles: null }),
    ).toBe("declared");
    expect(
      resolutionOf({ isConceptual: false, estimateLowCycles: 1, estimateHighCycles: 3 }),
    ).toBe("defined");
  });

  // AC-R4.4
  it("is concept for a conceptual piece, estimate or no estimate", () => {
    expect(
      resolutionOf({ isConceptual: true, estimateLowCycles: null, estimateHighCycles: null }),
    ).toBe("concept");
    expect(
      resolutionOf({ isConceptual: true, estimateLowCycles: 2, estimateHighCycles: 4 }),
    ).toBe("concept");
  });

  // AC-R4.2 — discovery and refinement look different AT EQUAL VOLUME. This is
  // the prototype lesson: a small discovered piece must not look refined.
  it("tells a discovered leaf from a refined leaf of the same volume", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        node("discovered", "root"),
        node("refined", "root", { estimateLowCycles: 1, estimateHighCycles: 1 }),
      ],
      rootKey: "root",
    });
    const discovered = result.byKey.get("discovered");
    const refined = result.byKey.get("refined");
    expect(discovered?.volume).toBe(refined?.volume);
    expect(discovered?.volume).toBe(UNESTIMATED_VOLUME);
    expect(discovered?.resolution).toBe("declared");
    expect(refined?.resolution).toBe("defined");
    expect(discovered?.volumeBasis).toBe("unestimated");
    expect(refined?.volumeBasis).toBe("estimated");
    expect(discovered?.fill).toBe("hatched");
    expect(refined?.fill).toBe("solid");
  });

  // AC-R4.3 / AC-8 — the weight trap, which is today's DEFAULT case: 0 of
  // 3,887 live tickets carry an estimate, so a bottom-up sum gives a 64-child
  // assembly 64x a 1-child assembly on identical evidence. Resolution must not
  // move with that count, and the disclosure channels must be present.
  it("gives two assemblies differing only in unestimated leaf count equal resolution", () => {
    const pieces = [node("root", null), node("small", "root"), node("large", "root")];
    pieces.push(node("small-leaf", "small"));
    for (let i = 0; i < 64; i += 1) pieces.push(node(`large-leaf-${i}`, "large"));
    const result = buildConstructionGrammar({ pieces, rootKey: "root" });
    const small = result.byKey.get("small");
    const large = result.byKey.get("large");

    expect(small?.resolution).toBe("declared");
    expect(large?.resolution).toBe("declared");
    expect(small?.volumeBasis).toBe("unestimated");
    expect(large?.volumeBasis).toBe("unestimated");
    // ...while the disclosure channels do differ, so no consumer can scale
    // drawn mass by the count without doing so against an explicit signal.
    expect(small?.volume).toBe(1);
    expect(large?.volume).toBe(64);
    expect(small?.countedLeafCount).toBe(1);
    expect(large?.countedLeafCount).toBe(64);
  });

  // BREAK: a mutant deriving resolution from `countedLeafCount > 1`, or from
  // `expanded`, passes the equality above only if both sides have children.
  // A leaf and a 64-child assembly must also agree.
  it("gives a bare leaf and a 64-child assembly the same resolution", () => {
    const pieces = [node("root", null), node("bare", "root"), node("big", "root")];
    for (let i = 0; i < 64; i += 1) pieces.push(node(`big-leaf-${i}`, "big"));
    const result = buildConstructionGrammar({ pieces, rootKey: "root" });
    expect(result.byKey.get("bare")?.resolution).toBe(
      result.byKey.get("big")?.resolution,
    );
    expect(result.byKey.get("bare")?.expanded).toBe(false);
    expect(result.byKey.get("big")?.expanded).toBe(true);
  });
});

describe("abandoned and held (AC-10, R5)", () => {
  it("emits abandoned for wont_do and held for blocked, as separate booleans", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        node("gone", "root", { state: "wont_do" }),
        node("stuck", "root", { state: "blocked", blockingIssues: "Upstream failed." }),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("gone")).toMatchObject({
      abandoned: true,
      held: false,
      heldReason: null,
    });
    expect(result.byKey.get("stuck")).toMatchObject({
      abandoned: false,
      held: true,
      heldReason: "Upstream failed.",
    });
  });

  // AC-R5.3 — heldReason's three sources, in order. StartHold is a refusal to
  // dispatch a leaf, never a block, so it is the FALLBACK: a failed run must
  // never be described as "this piece is conceptual".
  it("prefers the block's own message over the start hold reason", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("stuck", null, {
          state: "blocked",
          blockingIssues: "Upstream failed.",
          startHold: {
            codes: ["conceptual"],
            reasons: { conceptual: "This piece is conceptual." },
            clear_action: "resolve_conceptual",
          },
        }),
      ],
      rootKey: "stuck",
    });
    expect(result.pieces[0].heldReason).toBe("Upstream failed.");
  });

  it("falls back to the start hold reasons in codes order", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("stuck", null, {
          state: "blocked",
          blockingIssues: "",
          startHold: {
            codes: ["conceptual", "no_criteria"],
            reasons: { conceptual: "It is conceptual.", no_criteria: "It has no criteria." },
            clear_action: "resolve_conceptual",
          },
        }),
      ],
      rootKey: "stuck",
    });
    expect(result.pieces[0].heldReason).toBe("It is conceptual. It has no criteria.");
  });

  it("falls back to the named constant when nothing names the hold", () => {
    const result = buildConstructionGrammar({
      pieces: [node("stuck", null, { state: "blocked" })],
      rootKey: "stuck",
    });
    expect(result.pieces[0].heldReason).toBe(HELD_REASON_UNNAMED);
    expect(HELD_REASON_UNNAMED.length).toBeGreaterThan(0);
  });

  // BREAK: a whitespace-only block message is "" after trimming. A mutant
  // checking truthiness alone would emit "   " and -2896 would list a held
  // piece with a blank reason.
  it("does not accept a whitespace-only block message as a reason", () => {
    const result = buildConstructionGrammar({
      pieces: [node("stuck", null, { state: "blocked", blockingIssues: "   \n " })],
      rootKey: "stuck",
    });
    expect(result.pieces[0].heldReason).toBe(HELD_REASON_UNNAMED);
  });

  // AC-12's totality clause, at the one place untyped server JSON is indexed.
  // `codes` arrives over the wire, so a code naming an inherited property would
  // read a FUNCTION off the prototype, slip past a `?? ""` guard and throw on
  // `.trim()` out of a function that is promised never to throw.
  it("does not read a hold reason off the prototype chain", () => {
    const codes = ["constructor", "toString", "no_criteria"] as unknown as StartHold["codes"];
    expect(() =>
      buildConstructionGrammar({
        pieces: [
          node("stuck", null, {
            state: "blocked",
            blockingIssues: "",
            startHold: {
              codes,
              reasons: { no_criteria: "It has no criteria." },
              clear_action: "add_criteria",
            },
          }),
        ],
        rootKey: "stuck",
      }),
    ).not.toThrow();
    const result = buildConstructionGrammar({
      pieces: [
        node("stuck", null, {
          state: "blocked",
          blockingIssues: "",
          startHold: { codes, reasons: { no_criteria: "It has no criteria." }, clear_action: "add_criteria" },
        }),
      ],
      rootKey: "stuck",
    });
    expect(result.pieces[0].heldReason).toBe("It has no criteria.");
  });

  // BREAK: a mutant that computes heldReason unconditionally leaves a stale
  // reason on a piece that is no longer blocked.
  it.each(["backlog", "in_progress", "parked", "done", "wont_do"] as const)(
    "carries no held reason in state %s, even with a block message present",
    (state) => {
      const result = buildConstructionGrammar({
        pieces: [node("p", null, { state, blockingIssues: "Stale message." })],
        rootKey: "p",
      });
      expect(result.pieces[0].held).toBe(false);
      expect(result.pieces[0].heldReason).toBeNull();
    },
  );

  // BREAK: `held` must not suppress lifecycle, and `abandoned` must not either
  // (AC-R2.5's sibling at the flag level).
  it("keeps lifecycle independent of both flags", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("held-built", null, {
          state: "blocked",
          stages: IMPLEMENT_DONE,
          delivery: "on_base",
        }),
      ],
      rootKey: "held-built",
    });
    expect(result.pieces[0].lifecycle).toBe("validated");
    expect(result.pieces[0].held).toBe(true);
  });
});

describe("one channel per fact (AC-11, R6)", () => {
  it("emits five frozen grouping tokens and none of the reserved ones", () => {
    expect(COLOR_SLOT_TOKENS).toEqual([
      "var(--blue)",
      "var(--grn)",
      "var(--amb)",
      "var(--vio)",
      "var(--ball)",
    ]);
    expect(COLOR_SLOT_TOKENS).toHaveLength(5);
    expect(Object.isFrozen(COLOR_SLOT_TOKENS)).toBe(true);
    for (const reserved of ["var(--ac)", "var(--ac2)", "var(--red)", "var(--rdl)"]) {
      expect(COLOR_SLOT_TOKENS).not.toContain(reserved);
    }
  });

  // BREAK: the grammar emits a token NAME, never a colour value — both because
  // ts_theme_check rejects a literal and because a value cannot follow a theme.
  it("emits no colour value anywhere in its tokens", () => {
    for (const token of COLOR_SLOT_TOKENS) {
      expect(token).toMatch(/^var\(--[a-z0-9-]+\)$/);
    }
  });

  it("is stable and in range for a thousand keys (AC-R6.2)", () => {
    const keys = Array.from({ length: 1000 }, (_unused, i) => `assembly-${String(i).padStart(4, "0")}`);
    const slots = keys.map((key) => colorSlotForAssembly(key));
    for (const slot of slots) {
      expect(Number.isInteger(slot)).toBe(true);
      expect(slot).toBeGreaterThanOrEqual(0);
      expect(slot).toBeLessThan(COLOR_SLOT_TOKENS.length);
    }
    expect(keys.map((key) => colorSlotForAssembly(key))).toEqual(slots);
    // BREAK: every one of those keys is the SAME LENGTH, so a `key.length % 5`
    // hash — which would pass a stability-and-range test — collapses to one
    // slot here.
    expect(new Set(slots).size).toBe(COLOR_SLOT_TOKENS.length);
  });

  // BREAK: pins FNV-1a itself. An order-insensitive hash (a character sum)
  // gives "ab" and "ba" the same slot; these are the spec's exact values.
  it("is FNV-1a: order matters, and these keys land on these slots", () => {
    expect(colorSlotForAssembly("ab")).toBe(1);
    expect(colorSlotForAssembly("ba")).toBe(3);
    expect(colorSlotForAssembly("a")).toBe(0);
    expect(colorSlotForAssembly("")).toBe(1);
    expect(colorSlotForAssembly("lg-construction-view-2893")).toBe(3);
  });

  it("groups every piece under its direct assembly (AC-R6.3)", () => {
    const pieces = [
      node("root", null),
      node("asm-a", "root"),
      node("asm-b", "root"),
      node("deep", "asm-a"),
      node("deeper", "deep"),
      node("other", "asm-b"),
    ];
    const result = buildConstructionGrammar({ pieces, rootKey: "root" });
    const slotA = result.byKey.get("asm-a")?.colorSlot;
    expect(result.byKey.get("deep")?.colorSlot).toBe(slotA);
    expect(result.byKey.get("deeper")?.colorSlot).toBe(slotA);
    expect(result.byKey.get("deeper")?.assemblyKey).toBe("asm-a");
    expect(result.byKey.get("other")?.assemblyKey).toBe("asm-b");
    expect(result.byKey.get("asm-a")?.assemblyKey).toBe("asm-a");
    expect(result.byKey.get("root")?.assemblyKey).toBe("root");

    // Appending a leaf under a different assembly moves nothing.
    const appended = buildConstructionGrammar({
      pieces: [...pieces, node("late", "asm-b")],
      rootKey: "root",
    });
    expect(appended.byKey.get("asm-a")?.colorSlot).toBe(slotA);
    expect(appended.byKey.get("deeper")?.colorSlot).toBe(slotA);
  });

  // BREAK: a positional slot (`index % 5`) would pass every grouping test above
  // until the input is reordered.
  it("does not derive the slot from input position", () => {
    const forward = buildConstructionGrammar({
      pieces: [node("root", null), node("asm-a", "root"), node("asm-b", "root")],
      rootKey: "root",
    });
    const reversed = buildConstructionGrammar({
      pieces: [node("asm-b", "root"), node("asm-a", "root"), node("root", null)],
      rootKey: "root",
    });
    expect(reversed.byKey.get("asm-a")?.colorSlot).toBe(forward.byKey.get("asm-a")?.colorSlot);
    expect(reversed.byKey.get("asm-b")?.colorSlot).toBe(forward.byKey.get("asm-b")?.colorSlot);
  });

  it("names the token for its own slot", () => {
    const result = buildConstructionGrammar({ pieces: [node("solo", null)], rootKey: "solo" });
    const only = result.pieces[0];
    expect(only.colorToken).toBe(COLOR_SLOT_TOKENS[only.colorSlot]);
  });

  // AC-R6.4 — a dashed outline is the ONLY encoding of is_conceptual, and the
  // grammar must not substitute unestimated for conceptual to make the dash
  // visible on data where 0 of 3,887 tickets set the flag.
  it("dashes the outline for a conceptual piece and only for that", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        node("idea", "root", { isConceptual: true }),
        node("unestimated", "root"),
        node("estimated", "root", { estimateLowCycles: 1, estimateHighCycles: 2 }),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("idea")?.outline).toBe("dashed");
    expect(result.byKey.get("unestimated")?.outline).toBe("solid");
    expect(result.byKey.get("unestimated")?.fill).toBe("hatched");
    expect(result.byKey.get("estimated")?.outline).toBe("solid");
  });

  // BREAK: the dash must not be driven by abandoned, held, floating or
  // lifecycle either — each is a plausible "make the dash visible" substitution.
  it.each([
    ["abandoned", { state: "wont_do" } as Partial<ConstructionPiece>],
    ["held", { state: "blocked" } as Partial<ConstructionPiece>],
    ["planned", { stages: ALL_PENDING } as Partial<ConstructionPiece>],
    ["started", { stages: IMPLEMENT_RUNNING } as Partial<ConstructionPiece>],
  ])("keeps a solid outline for a non-conceptual %s piece", (_label, extra) => {
    const result = buildConstructionGrammar({
      pieces: [node("p", null, extra)],
      rootKey: "p",
    });
    expect(result.pieces[0].outline).toBe("solid");
  });

  it("dashes a conceptual piece that is also estimated and built", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("p", null, {
          isConceptual: true,
          estimateLowCycles: 2,
          estimateHighCycles: 2,
          stages: IMPLEMENT_DONE,
          delivery: "on_base",
        }),
      ],
      rootKey: "p",
    });
    expect(result.pieces[0].outline).toBe("dashed");
    expect(result.pieces[0].resolution).toBe("concept");
  });

  // AC-R6.5 — fill carries evidenced-ness, and mixed mass is not solid.
  it("fills solid only for an estimated basis", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        node("all-estimated", "root"),
        node("mixed", "root"),
        node("all-unestimated", "root"),
        node("e1", "all-estimated", { estimateLowCycles: 1, estimateHighCycles: 1 }),
        node("e2", "mixed", { estimateLowCycles: 1, estimateHighCycles: 1 }),
        node("u1", "mixed"),
        node("u2", "all-unestimated"),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("all-estimated")).toMatchObject({
      volumeBasis: "estimated",
      fill: "solid",
    });
    expect(result.byKey.get("mixed")).toMatchObject({ volumeBasis: "mixed", fill: "hatched" });
    expect(result.byKey.get("all-unestimated")).toMatchObject({
      volumeBasis: "unestimated",
      fill: "hatched",
    });
  });

  // AC-R6.6 / AC-9 — opacity is the FILL's, so an 83%-planned structure keeps
  // its silhouette. A mutant applying lifecycle opacity to the stroke passes
  // every fill test.
  it("holds strokeOpacity at 1 for all four lifecycle values", () => {
    const rows: Array<[string, Partial<ConstructionPiece>]> = [
      ["planned", { state: "backlog", stages: ALL_PENDING }],
      ["started", { state: "backlog", stages: IMPLEMENT_RUNNING }],
      ["implemented", { state: "done", stages: IMPLEMENT_DONE, delivery: "landed_not_on_base" }],
      ["validated", { state: "done", stages: IMPLEMENT_DONE, delivery: "on_base" }],
    ];
    for (const [expected, extra] of rows) {
      const result = buildConstructionGrammar({
        pieces: [node("p", null, extra)],
        rootKey: "p",
      });
      const only = result.pieces[0];
      expect(only.lifecycle).toBe(expected);
      expect(only.strokeOpacity).toBe(1);
      expect(only.fillOpacity).toBe(LIFECYCLE_FILL_OPACITY[only.lifecycle]);
    }
  });
});

describe("floating and totality (AC-12, R7)", () => {
  // AC-R7.1 — an empty set returns an empty result so -2896 can draw an empty
  // state, rather than being thrown into an error state.
  it("returns an empty result for an empty piece set", () => {
    const result = buildConstructionGrammar({ pieces: [], rootKey: null });
    expect(result.pieces).toEqual([]);
    expect(result.floatingKeys).toEqual([]);
    expect(result.byKey.size).toBe(0);
    expect(result.rootKey).toBeNull();
  });

  // AC-R7.5 — a real subtree root has a parent OUTSIDE the handed set, so
  // inferring the root from `parentKey === null` would mark it floating on
  // every live row.
  it("does not float the named root", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("child", "root")],
      rootKey: "root",
    });
    expect(result.byKey.get("root")?.floating).toBe(false);
    expect(result.byKey.get("root")?.floatingReason).toBeNull();
    expect(result.byKey.get("root")?.depth).toBe(0);
    expect(result.floatingKeys).toEqual([]);
  });

  // AC-R7.5, the live shape: the named root's own `parentKey` points at its
  // milestone, which is OUTSIDE the handed set. `rootKey` exists so that root is
  // not floated; it must beat `parent_missing`, not only `no_parent_in_set`.
  it("does not float the named root when its parent is outside the handed set", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", "milestone-outside-set"), node("child", "root")],
      rootKey: "root",
    });
    expect(result.byKey.get("root")?.floating).toBe(false);
    expect(result.byKey.get("root")?.floatingReason).toBeNull();
    expect(result.floatingKeys).toEqual([]);
  });

  // The exemption is STRUCTURAL only, and this is the boundary. A root the
  // grammar can neither label nor name is still an anonymous brick, which AC-6
  // forbids without qualifying it by position, so the naming causes outlive the
  // root exemption. The alternative — exempting the root from everything — would
  // emit the one piece every consumer draws first as "(unnamed piece)" with no
  // reason for -2896 to list it by.
  it("still floats the named root when it can be neither labelled nor named", () => {
    const result = buildConstructionGrammar({
      pieces: [
        piece({ pieceKey: "root", parentKey: "milestone-outside-set", label: "", ticketExternalId: "" }),
        node("child", "root"),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("root")).toMatchObject({
      label: UNLABELED_LABEL,
      floating: true,
      floatingReason: "unlabeled",
    });
    // The structural exemption still held: it did not fall through to
    // parent_missing on the way.
    expect(result.byKey.get("root")?.floatingReason).not.toBe("parent_missing");
  });

  // BREAK: the exemption must beat `cycle` too, not only the two parent causes,
  // and the roll-up must stay finite while it does.
  it("does not float a named root whose parent chain cycles, and still terminates", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", "mid"), node("mid", "root")],
      rootKey: "root",
    });
    expect(result.byKey.get("root")?.floating).toBe(false);
    expect(result.byKey.get("root")?.floatingReason).toBeNull();
    expect(result.byKey.get("mid")?.floatingReason).toBe("cycle");
    expect(result.byKey.get("root")?.volume).toBe(UNESTIMATED_VOLUME);
  });

  // An unresolvable rootKey and no rootKey at all are DIFFERENT facts that both
  // leave `rootKey: null`, and the difference is not small: on the live-shape
  // tree a resolved root gives 15 assemblies across 5 colour slots while an
  // unresolvable one collapses the structure to one assembly on one slot. The
  // grammar names it rather than letting -2896 draw the flattened version.
  it("names a rootKey that resolves to nothing instead of collapsing it to null", () => {
    const missing = buildConstructionGrammar({
      pieces: [node("a", null), node("b", "a")],
      rootKey: "not-in-the-set",
    });
    expect(missing.rootKey).toBeNull();
    expect(missing.unresolvedRootKey).toBe("not-in-the-set");

    const resolved = buildConstructionGrammar({
      pieces: [node("a", null), node("b", "a")],
      rootKey: "a",
    });
    expect(resolved.rootKey).toBe("a");
    expect(resolved.unresolvedRootKey).toBeNull();

    // No root asked for is not a defect, so it names nothing.
    const none = buildConstructionGrammar({ pieces: [node("a", null)], rootKey: null });
    expect(none.rootKey).toBeNull();
    expect(none.unresolvedRootKey).toBeNull();
    expect(buildConstructionGrammar({ pieces: [], rootKey: null }).unresolvedRootKey).toBeNull();
  });

  // AC-R7.2 — one case per FloatingReason, none of which throws.
  it("floats a parentless non-root piece as no_parent_in_set", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("orphan", null)],
      rootKey: "root",
    });
    expect(result.byKey.get("orphan")).toMatchObject({
      floating: true,
      floatingReason: "no_parent_in_set",
    });
  });

  it("floats a piece whose parent is absent from the set as parent_missing", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("lost", "not-here")],
      rootKey: "root",
    });
    expect(result.byKey.get("lost")).toMatchObject({
      floating: true,
      floatingReason: "parent_missing",
    });
  });

  // AC-R7.3 — an unbounded ancestor walk is the one input that could actually
  // make this module throw.
  it("survives a two-node parent cycle without throwing or hanging", () => {
    const result = buildConstructionGrammar({
      pieces: [node("a", "b"), node("b", "a")],
      rootKey: null,
    });
    expect(result.byKey.get("a")?.floatingReason).toBe("cycle");
    expect(result.byKey.get("b")?.floatingReason).toBe("cycle");
    expect(result.byKey.get("a")?.floating).toBe(true);
  });

  // BREAK: a self-parent is the one-node cycle, and a depth cap of 2 would
  // pass the two-node case while a longer ring still overflowed.
  it("survives a self-parent and a long cycle", () => {
    expect(
      buildConstructionGrammar({ pieces: [node("self", "self")], rootKey: null }).pieces[0]
        .floatingReason,
    ).toBe("cycle");
    const ring = Array.from({ length: 500 }, (_unused, i) =>
      node(`r-${i}`, `r-${(i + 1) % 500}`),
    );
    const result = buildConstructionGrammar({ pieces: ring, rootKey: null });
    expect(result.pieces).toHaveLength(500);
    for (const p of result.pieces) expect(p.floatingReason).toBe("cycle");
  });

  // BREAK: a deep but ACYCLIC chain must not be mistaken for a cycle by a
  // depth cap, and must not overflow either.
  it("walks a deep acyclic chain without calling it a cycle", () => {
    const depth = 500;
    const pieces = [node("c-0", null)];
    for (let i = 1; i < depth; i += 1) pieces.push(node(`c-${i}`, `c-${i - 1}`));
    const result = buildConstructionGrammar({ pieces, rootKey: "c-0" });
    expect(result.floatingKeys).toEqual([]);
    expect(result.byKey.get(`c-${depth - 1}`)?.depth).toBe(depth - 1);
    expect(result.byKey.get("c-0")?.volume).toBe(UNESTIMATED_VOLUME);
  });

  // AC-R7.4 — never an anonymous brick.
  it("names and floats an unlabeled piece", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), piece({ pieceKey: "u", parentKey: "root", label: "", ticketExternalId: "" })],
      rootKey: "root",
    });
    expect(result.byKey.get("u")).toMatchObject({
      label: UNLABELED_LABEL,
      floating: true,
      floatingReason: "unlabeled",
    });
    expect(UNLABELED_LABEL).toBe("(unnamed piece)");
  });

  // BREAK: "unlabeled" means neither a label NOR an external id. A piece with
  // only an external id is addressable and must keep its own label handling.
  it("does not float a piece that has an external id but no title", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        piece({ pieceKey: "k", parentKey: "root", label: "   ", ticketExternalId: "lg-x-1" }),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("k")?.floating).toBe(false);
  });

  it("synthesises a key for a piece with no piece key", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), piece({ pieceKey: "  ", parentKey: "root", label: "Nameless" })],
      rootKey: "root",
    });
    const synthetic = result.pieces[1];
    expect(synthetic.floating).toBe(true);
    expect(synthetic.floatingReason).toBe("no_piece_key");
    expect(synthetic.pieceKey.trim().length).toBeGreaterThan(0);
    expect(result.byKey.get(synthetic.pieceKey)).toBe(synthetic);
  });

  // BREAK: reason precedence. A piece that is both parentless and unlabeled
  // must report the FIRST cause in the documented order, or two consumers
  // listing by reason disagree.
  it("reports the first applicable floating reason", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        piece({ pieceKey: "x", parentKey: null, label: "", ticketExternalId: "" }),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("x")?.floatingReason).toBe("no_parent_in_set");
  });

  // AC-12's totality clause: an unclassifiable piece comes BACK, flagged.
  it("returns a wholly malformed piece rather than throwing", () => {
    expect(() =>
      buildConstructionGrammar({
        pieces: [piece({ pieceKey: "", parentKey: "ghost", label: "", ticketExternalId: "" })],
        rootKey: null,
      }),
    ).not.toThrow();
    const result = buildConstructionGrammar({
      pieces: [piece({ pieceKey: "", parentKey: "ghost", label: "", ticketExternalId: "" })],
      rootKey: null,
    });
    expect(result.pieces).toHaveLength(1);
    expect(result.pieces[0]).toMatchObject({
      floating: true,
      volume: UNESTIMATED_VOLUME,
      volumeBasis: "unestimated",
      resolution: "declared",
      lifecycle: "planned",
      label: UNLABELED_LABEL,
    });
    expect(result.pieces[0].floatingReason).not.toBeNull();
  });

  // BREAK: a rootKey naming a piece that is not in the set must not produce a
  // phantom root, and must not throw.
  it("treats a rootKey absent from the set as no root at all", () => {
    const result = buildConstructionGrammar({
      pieces: [node("a", null), node("b", "a")],
      rootKey: "missing",
    });
    expect(result.byKey.get("a")?.floating).toBe(true);
    expect(result.byKey.get("a")?.floatingReason).toBe("no_parent_in_set");
    expect(result.byKey.get("b")?.floating).toBe(false);
  });

  // AC-R7.6
  it("lists floating keys in input order, each resolving in byKey", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("f2", null), node("kept", "root"), node("f1", "nowhere")],
      rootKey: "root",
    });
    expect(result.floatingKeys).toEqual(["f2", "f1"]);
    for (const key of result.floatingKeys) {
      expect(result.byKey.get(key)?.floating).toBe(true);
    }
  });

  it("gives a floating piece depth 0 and its own assembly", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("orphan", null), node("under", "orphan")],
      rootKey: "root",
    });
    expect(result.byKey.get("orphan")?.depth).toBe(0);
    expect(result.byKey.get("orphan")?.assemblyKey).toBe("orphan");
    expect(result.byKey.get("under")?.assemblyKey).toBe("orphan");
  });
});

describe("the emitted shape (AC-6, R8)", () => {
  // AC-R8.1 / AC-R8.2 — exactly these keys: a property no named consumer reads
  // cannot be added, and none of these can be dropped.
  it("emits exactly the 25 named keys, in order", () => {
    expect([...GRAMMAR_PROPERTY_KEYS]).toEqual(EXPECTED_KEYS);
    expect(GRAMMAR_PROPERTY_KEYS).toHaveLength(25);
    expect(Object.isFrozen(GRAMMAR_PROPERTY_KEYS)).toBe(true);
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("child", "root")],
      rootKey: "root",
    });
    for (const p of result.pieces) {
      expect(Object.keys(p)).toEqual(EXPECTED_KEYS);
    }
  });

  // AC-R3.9 — height never implies foundation unless it comes from
  // dependencies, so the grammar emits no height; and completion appears beside
  // resolution, never as one percentage.
  it("emits no height and no combined completion percentage", () => {
    expect(GRAMMAR_PROPERTY_KEYS).not.toContain("height");
    const offenders = GRAMMAR_PROPERTY_KEYS.filter((key) =>
      /percent|progress|complete(d|ness)?$/i.test(key),
    );
    expect(offenders).toEqual([]);
    expect(GRAMMAR_PROPERTY_KEYS).toContain("lifecycle");
  });

  // AC-6's action clause: every drawn piece leads to its ticket.
  it("carries the identity, the link target and the accessible name on every piece", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("child", "root")],
      rootKey: "root",
    });
    for (const p of result.pieces) {
      expect(typeof p.pieceKey).toBe("string");
      expect(p.pieceKey.length).toBeGreaterThan(0);
      expect(typeof p.ticketExternalId).toBe("string");
      expect(p.label.length).toBeGreaterThan(0);
    }
  });

  // AC-R8.4 — a duplicate pieceKey must not silently lose a piece.
  it("suffixes duplicate piece keys so byKey loses nothing", () => {
    const result = buildConstructionGrammar({
      pieces: [
        node("root", null),
        piece({ pieceKey: "dup", parentKey: "root", label: "First", ticketExternalId: "a" }),
        piece({ pieceKey: "dup", parentKey: "root", label: "Second", ticketExternalId: "b" }),
        piece({ pieceKey: "dup", parentKey: "root", label: "Third", ticketExternalId: "c" }),
      ],
      rootKey: "root",
    });
    expect(result.pieces.map((p) => p.pieceKey)).toEqual(["root", "dup", "dup#2", "dup#3"]);
    expect(result.byKey.size).toBe(result.pieces.length);
    for (const p of result.pieces) {
      expect(result.byKey.get(p.pieceKey)).toBe(p);
    }
  });

  // AC-R8.5
  it.each([
    ["build", false],
    ["fix", false],
    ["investigate", false],
    ["renovate", false],
    ["scaffold", true],
  ])("flags kind %s as scaffold=%s", (kind, expected) => {
    const result = buildConstructionGrammar({
      pieces: [node("p", null, { kind })],
      rootKey: "p",
    });
    expect(result.pieces[0].scaffold).toBe(expected);
  });

  // AC-R8.6
  it("measures depth from the named root", () => {
    const result = buildConstructionGrammar({
      pieces: [node("root", null), node("asm", "root"), node("leaf", "asm"), node("orphan", null)],
      rootKey: "root",
    });
    expect(result.byKey.get("root")?.depth).toBe(0);
    expect(result.byKey.get("asm")?.depth).toBe(1);
    expect(result.byKey.get("leaf")?.depth).toBe(2);
    expect(result.byKey.get("orphan")?.depth).toBe(0);
  });

  // AC-R1.1 / AC-R1.2 — purity at the call level.
  it("is referentially transparent and mutates nothing", () => {
    const input = {
      pieces: [node("root", null), node("child", "root", { state: "wont_do" as const })],
      rootKey: "root",
    };
    const before = deepClone(input);
    const first = buildConstructionGrammar(input);
    const second = buildConstructionGrammar(input);
    expect(first).toEqual(second);
    expect(input).toEqual(before);
  });

  it("preserves input order in the emitted list", () => {
    const keys = ["z", "a", "m", "b"];
    const result = buildConstructionGrammar({
      pieces: keys.map((key) => node(key, key === "z" ? null : "z")),
      rootKey: "z",
    });
    expect(result.pieces.map((p) => p.pieceKey)).toEqual(keys);
    expect(result.rootKey).toBe("z");
  });

  it("agrees with LIFECYCLE_ORDER on the opacity it emits", () => {
    const result = buildConstructionGrammar({ pieces: [node("p", null)], rootKey: "p" });
    expect(LIFECYCLE_ORDER).toContain(result.pieces[0].lifecycle);
  });
});
