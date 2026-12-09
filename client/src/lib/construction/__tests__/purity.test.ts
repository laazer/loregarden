// R0 — the module is pure: no layout, no DOM, no React, no API call, and no
// colour literal. These are read off the sources with fs, because a type system
// cannot say "this module must stay reachable from nothing but data".
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

const DIR = join(__dirname, "..");
const SOURCE_FILES = ["index.ts", "pieceInput.ts", "lifecycle.ts", "volume.ts", "color.ts", "grammar.ts"];

function read(name: string): string {
  return readFileSync(join(DIR, name), "utf8");
}

/** Every `from "..."` specifier in a file. */
function importsOf(source: string): string[] {
  return [...source.matchAll(/\bfrom\s+"([^"]+)"/g)].map((match) => match[1]);
}

describe("module layout (AC-R0.1)", () => {
  it("is exactly these six source files, plus tests", () => {
    const present = readdirSync(DIR, { withFileTypes: true })
      .filter((entry) => entry.isFile() && entry.name.endsWith(".ts"))
      .map((entry) => entry.name)
      .sort();
    expect(present).toEqual([...SOURCE_FILES].sort());
  });
});

describe("purity (AC-1, AC-R0.2)", () => {
  it.each(SOURCE_FILES)("imports nothing outside the permitted set — %s", (name) => {
    const permitted = new Set(["../../api/types"]);
    for (const specifier of importsOf(read(name))) {
      const allowed = permitted.has(specifier) || /^\.\/[A-Za-z]+$/.test(specifier);
      expect(allowed).toBe(true);
    }
  });

  it.each(SOURCE_FILES)("touches no DOM, no React and no renderer — %s", (name) => {
    const source = read(name);
    for (const forbidden of [
      "document.",
      "window.",
      'from "react"',
      'from "react-dom"',
      "pixi.js",
      "../../components/",
      "../../state/",
      "../../api/client",
    ]) {
      expect(source).not.toContain(forbidden);
    }
  });

  // BREAK: the one import that is permitted must stay a TYPE import. A value
  // import from the API layer would pull the client into a pure module.
  it.each(SOURCE_FILES)("imports the API types as types only — %s", (name) => {
    const source = read(name);
    for (const line of source.split("\n")) {
      if (line.includes('from "../../api/types"')) {
        expect(line.trimStart().startsWith("import type")).toBe(true);
      }
    }
  });

  // AC-R6.7 / ts_theme_check: a colour VALUE can never follow a theme, so the
  // grammar emits only `var(--…)` names.
  it.each(SOURCE_FILES)("contains no colour literal — %s", (name) => {
    const source = read(name);
    expect(source).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(source).not.toMatch(/\b(?:rgba?|hsla?|color-mix)\s*\(/);
  });

  // The ts-unreachable gate walks imports from client/index.html, and tests do
  // not count as reaching. Without this marker the whole commit fails, and the
  // ticket it names is the consumer that will wire the module in.
  it("carries the kept-for marker on the first line of index.ts", () => {
    const first = read("index.ts").split("\n")[0];
    expect(first).toBe(
      "// kept-for: lg-construction-view-2894 - the per-piece volumes and resolution its geometry is derived from",
    );
  });
});

describe("the question and the action, stated in the module docstring (AC-6, AC-R8.3)", () => {
  const head = read("index.ts").split("\n").slice(0, 60).join("\n");

  it("states the one operator question every emitted property serves", () => {
    expect(head).toContain(
      "where in this initiative is the work still unknown, unbuilt, or abandoned?",
    );
  });

  it("names the three properties that make the action possible", () => {
    for (const property of ["pieceKey", "label", "ticketExternalId"]) {
      expect(head).toContain(property);
    }
  });

  it("names both consumers it emits properties for", () => {
    expect(head).toContain("-2894");
    expect(head).toContain("-2896");
  });

  // BREAK: the two obligations the grammar cannot enforce are the easiest thing
  // to drop from a docstring, and dropping them is how a dishonest colour
  // legend or a silently dropped floating piece gets built downstream.
  it("states the two obligations it cannot enforce", () => {
    expect(head).toMatch(/no colour legend/i);
    expect(head).toMatch(/list floating pieces by name/i);
  });

  it("says it emits no height", () => {
    expect(head).toMatch(/no `?height`?/i);
  });
});
