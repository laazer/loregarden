// UX-1 and UX-2 — the module's declared face, and the exact set of fields it
// emits.
//
// Both halves are read off the SOURCE with fs, for the reason purity.test.ts
// gives: a type system cannot say "this module must name a consumer for every
// field it emits", and a docstring is the first thing an edit drops.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  COLOR_SLOT_TOKENS,
  LAYOUT_RESULT_KEYS,
  PLACEMENT_PROPERTY_KEYS,
  buildConstructionGrammar,
  colorSlotForAssembly,
  fnv1a32,
  layoutConstruction,
} from "../index";
import { buildLiveShapeTree } from "./pieceFactory";

const DIR = join(__dirname, "..");

function read(name: string): string {
  return readFileSync(join(DIR, name), "utf8");
}

function liveLayout() {
  const tree = buildLiveShapeTree();
  const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
  return { grammar, layout: layoutConstruction(grammar) };
}

describe("the question it answers and the modules it is not (UX-1)", () => {
  it("states the one operator question its output serves", () => {
    expect(read("layout.ts")).toContain(
      "is this the same structure I learned last week, and where in it did the new work land?",
    );
  });

  // UX-1: a field with no named consumer is not emitted, so the docstring
  // carries one row per emitted field. Asserted field-by-field rather than as a
  // word count, because a table that loses the row for the field someone later
  // deletes is exactly how a consumerless field gets in.
  it("names a consumer for every field it emits", () => {
    const head = read("layout.ts");
    for (const field of [...LAYOUT_RESULT_KEYS, ...PLACEMENT_PROPERTY_KEYS]) {
      expect(head).toContain(field);
    }
    for (const consumer of ["-2896", "-2897", "-2895", "-2899", "-2900"]) {
      expect(head).toContain(consumer);
    }
  });

  // BREAK: "we already have three layout modules" is the reuse a reviewer will
  // suggest and the one that cannot satisfy AC-2, because each of the three
  // places a piece from its siblings. The docstring names them so the next
  // reader does not have to re-derive the refusal.
  it("names each existing layout module and why it is not this rule", () => {
    const head = read("layout.ts");
    for (const module of [
      "memoryMapLayout.ts",
      "diskUsage.ts",
      "ganttLayout.ts",
      "gridLayout.ts",
    ]) {
      expect(head).toContain(module);
    }
  });

  // A4: AC-2's properties hold with `supporting: []`. A supporting edge MAY move
  // pieces downstream of it, and that exception is named in the module rather
  // than left for a reviewer to find as a contradiction between AC-2 and AC-4.
  it("names the one exception to append stability, the supporting edge", () => {
    expect(read("layout.ts")).toMatch(/supporting/i);
    expect(read("layout.ts")).toMatch(/AC-2|append/);
  });

  // UX-5 — the site that accepts overlap is a CEILING, not a waiver: the code is
  // knowingly insufficient and names the quantity that closes it.
  it("carries a ceiling marker naming the saturating piece count and the upgrade path", () => {
    const source = read("layout.ts");
    const marker = source.split("\n").find((line) => line.includes("ceiling:"));
    expect(marker).toBeDefined();
    expect(marker ?? "").toMatch(/upgrade/);
    expect(source).toContain("-2897");
    expect(source).not.toContain("silent-ok:");
  });

  // UX-7 / R6 — the edge input is declared locally, as pieceInput.ts already is
  // and for the same reason: the fields reach the browser only on TicketDetail.
  it("declares the edge input locally, naming the server schema and the widening ticket", () => {
    const source = read("supporting.ts");
    expect(source).toContain("schemas.py");
    expect(source).toContain("-2896");
  });

  // AC-4 — one docstring stating the admissible set, against which every
  // rejection branch is checked, rather than each branch carrying its own theory.
  it("states the admissible supporting set once, with every rejection reason named", () => {
    const source = read("supporting.ts");
    for (const reason of [
      "depends_on",
      "assemblyKey",
      "floating",
      "acyclic",
    ]) {
      expect(source).toContain(reason);
    }
  });
});

describe("the fields it emits, and only those (UX-2)", () => {
  it("emits exactly the named placement keys for every piece", () => {
    expect([...PLACEMENT_PROPERTY_KEYS]).toEqual([
      "pieceKey",
      "position",
      "footprint",
      "supportLayer",
      "collapsed",
    ]);
    expect(Object.isFrozen(PLACEMENT_PROPERTY_KEYS)).toBe(true);
    const { layout } = liveLayout();
    expect(layout.pieces.length).toBeGreaterThan(0);
    for (const placement of layout.pieces) {
      expect(Object.keys(placement)).toEqual([...PLACEMENT_PROPERTY_KEYS]);
      expect(Object.keys(placement.position)).toEqual(["x", "y"]);
      expect(Object.keys(placement.footprint)).toEqual(["x", "y", "width", "height"]);
    }
  });

  it("emits exactly the named result keys", () => {
    expect([...LAYOUT_RESULT_KEYS]).toEqual([
      "pieces",
      "byKey",
      "rootBounds",
      "bounds",
      "hiddenKeys",
      "floatingKeys",
      "overlaps",
    ]);
    expect(Object.isFrozen(LAYOUT_RESULT_KEYS)).toBe(true);
    const { layout } = liveLayout();
    expect(Object.keys(layout)).toEqual([...LAYOUT_RESULT_KEYS]);
    expect(Object.keys(layout.overlaps)).toEqual(["count", "pairs"]);
    expect(Object.keys(layout.rootBounds)).toEqual(["x", "y", "width", "height"]);
    expect(Object.keys(layout.bounds)).toEqual(["x", "y", "width", "height"]);
  });

  // BREAK: the key-set rows above pass for a placement that carries a `height`,
  // a colour or a duration as long as the frozen array was widened to match.
  // These are the fields UX-2 forbids by NAME, so they are named here too.
  it("emits no pixel size, no colour, no height and no motion value", () => {
    const forbidden = [
      "height",
      "color",
      "colour",
      "colorToken",
      "token",
      "duration",
      "easing",
      "transition",
      "px",
      "opacity",
      "label",
    ];
    for (const key of PLACEMENT_PROPERTY_KEYS) {
      expect(forbidden).not.toContain(key);
    }
    for (const key of LAYOUT_RESULT_KEYS) {
      expect(forbidden).not.toContain(key);
    }
    // `Box` legitimately carries a `height`; nothing else may.
    const { layout } = liveLayout();
    for (const placement of layout.pieces) {
      expect(placement).not.toHaveProperty("height");
      expect(placement).not.toHaveProperty("drawOrder");
    }
  });

  // UX-2 — the order IS the back-to-front order, carried by the array rather
  // than by a per-piece ordinal that would shift for existing pieces on append.
  it("emits pieces back to front, depth ascending then pieceKey lexicographic", () => {
    const { grammar, layout } = liveLayout();
    const keyed = layout.pieces.map((p) => ({
      depth: grammar.byKey.get(p.pieceKey)?.depth ?? -1,
      pieceKey: p.pieceKey,
    }));
    const sorted = [...keyed].sort(
      (a, b) => a.depth - b.depth || (a.pieceKey < b.pieceKey ? -1 : a.pieceKey > b.pieceKey ? 1 : 0),
    );
    expect(keyed).toEqual(sorted);
    // Non-vacuity: more than one depth is present, so the primary key is doing work.
    expect(new Set(keyed.map((k) => k.depth)).size).toBeGreaterThan(1);
  });

  it("indexes every emitted piece in byKey, losing none to a collision", () => {
    const { layout } = liveLayout();
    expect(layout.byKey.size).toBe(layout.pieces.length);
    for (const placement of layout.pieces) {
      expect(layout.byKey.get(placement.pieceKey)).toEqual(placement);
    }
  });
});

describe("neither new module reads a clock or a random source (AC-1)", () => {
  it("contains no Math.random and no Date in either new module", () => {
    for (const name of ["layout.ts", "supporting.ts"]) {
      const source = read(name);
      expect(source).not.toMatch(/Math\s*\.\s*random/);
      expect(source).not.toMatch(/\bnew\s+Date\b/);
      expect(source).not.toMatch(/\bDate\s*\.\s*now\b/);
      expect(source).not.toMatch(/performance\s*\.\s*now/);
    }
  });

  // The arithmetic is restricted so the result is bit-reproducible across
  // machines: `Math.sqrt`, `Math.min`/`max`, `Math.imul` and the four
  // operators. A trig or exponential call is the mutant this kills.
  it("uses no transcendental or platform-variable arithmetic", () => {
    for (const name of ["layout.ts", "supporting.ts"]) {
      const source = read(name);
      expect(source).not.toMatch(/Math\s*\.\s*(?:sin|cos|tan|atan2|exp|log|pow|cbrt|hypot)\b/);
      expect(source).not.toMatch(/\*\*/);
    }
  });

  // AC-1 — the hash is IMPORTED from color.ts. A second FNV written inline
  // drifts from the first and makes the colour grouping and the geometry
  // disagree about identity.
  it("imports the identity hash from color.ts rather than writing a second one", () => {
    const source = read("layout.ts");
    expect(source).toMatch(/from "\.\/color"/);
    expect(source).not.toContain("2166136261");
    expect(source).not.toContain("16777619");
  });

  // color.ts's only change in this ticket: the hash `colorSlotForAssembly`
  // already computes is exported under its own name. Asserted as an IDENTITY
  // against the existing slot function, so the export cannot drift into a second
  // hash that happens to compile.
  it("exports color.ts's own FNV-1a, still the one the colour slot is taken from", () => {
    for (const key of ["root-0", "asm-01", "asm-14", "leaf-13-7", "", "a"]) {
      const hash = fnv1a32(key);
      expect(Number.isInteger(hash)).toBe(true);
      expect(hash).toBeGreaterThanOrEqual(0);
      expect(hash).toBeLessThanOrEqual(0xffffffff);
      expect(colorSlotForAssembly(key)).toBe(hash % COLOR_SLOT_TOKENS.length);
    }
    // Non-vacuity: the hash separates keys rather than returning a constant.
    const keys = ["a", "b", "c", "asm-01", "asm-02", "asm-03", "leaf-1-1", "leaf-1-2"];
    expect(new Set(keys.map(fnv1a32)).size).toBe(keys.length);
    // The known value of the empty key pins the offset basis itself.
    expect(fnv1a32("")).toBe(2166136261);
  });
});
