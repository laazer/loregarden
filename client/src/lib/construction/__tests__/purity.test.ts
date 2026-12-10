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

// AC-1's and AC-11's only proof of "no layout or DOM dependency" and "no colour
// value" lives in this block, so each test below carries ONE LITERAL name and
// loops over the six source files inside its body. An `it.each(SOURCE_FILES)`
// name is built at runtime, and the criterion gate finds a test by scanning the
// source for its literal name: those four reported `not found`, which left the
// criteria with passing tests that could not be named as their proof. The loop
// keeps the coverage, and every failure names the file it came from.
describe("purity (AC-1, AC-R0.2)", () => {
  it("imports nothing outside the permitted set, in all six source files", () => {
    const permitted = new Set(["../../api/types"]);
    const offenders: string[] = [];
    for (const name of SOURCE_FILES) {
      for (const specifier of importsOf(read(name))) {
        const allowed = permitted.has(specifier) || /^\.\/[A-Za-z]+$/.test(specifier);
        if (!allowed) offenders.push(`${name} imports ${specifier}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  it("touches no DOM, no React and no renderer, in all six source files", () => {
    const forbidden = [
      "document.",
      "window.",
      'from "react"',
      'from "react-dom"',
      "pixi.js",
      "../../components/",
      "../../state/",
      "../../api/client",
    ];
    const offenders: string[] = [];
    for (const name of SOURCE_FILES) {
      const source = read(name);
      for (const needle of forbidden) {
        if (source.includes(needle)) offenders.push(`${name} contains ${needle}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  // BREAK: the one import that is permitted must stay a TYPE import. A value
  // import from the API layer would pull the client into a pure module.
  it("imports the API types as types only, in all six source files", () => {
    const offenders: string[] = [];
    for (const name of SOURCE_FILES) {
      for (const line of read(name).split("\n")) {
        if (!line.includes('from "../../api/types"')) continue;
        if (!line.trimStart().startsWith("import type")) offenders.push(`${name}: ${line.trim()}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  // AC-R6.7 / ts_theme_check: a colour VALUE can never follow a theme, so the
  // grammar emits only `var(--…)` names.
  it("contains no colour literal, in all six source files", () => {
    const offenders: string[] = [];
    for (const name of SOURCE_FILES) {
      const source = read(name);
      const hex = source.match(/#[0-9a-fA-F]{3,8}\b/);
      if (hex !== null) offenders.push(`${name}: ${hex[0]}`);
      const fn = source.match(/\b(?:rgba?|hsla?|color-mix)\s*\(/);
      if (fn !== null) offenders.push(`${name}: ${fn[0]}`);
    }
    expect(offenders).toEqual([]);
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
