import fs from "node:fs";
import path from "node:path";

const HIVE_COMPONENTS_DIR = path.resolve(__dirname, "..");
const HIVE_LIB_DIR = path.resolve(__dirname, "../../../../lib/hive");

const WALL_CLOCK_RE = /\bDate\.now\b|\bperformance\.now\b|\bnew\s+Date\s*\(\s*\)/;

function walkSourceFiles(dir: string): string[] {
  const results: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__tests__") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkSourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(entry.name)) {
      results.push(full);
    }
  }
  return results;
}

/**
 * Strip `//` line comments and `/* ... *\/` block comments while preserving
 * line count (every newline inside a block comment stays a newline) so
 * reported `file:line` numbers match the original source.
 */
export function stripCommentsPreservingLines(source: string): string {
  let out = "";
  let i = 0;
  while (i < source.length) {
    const ch = source[i]!;
    const next = source[i + 1];
    if (ch === "/" && next === "/") {
      i += 2;
      while (i < source.length && source[i] !== "\n") i += 1;
      continue;
    }
    if (ch === "/" && next === "*") {
      i += 2;
      while (i < source.length && !(source[i] === "*" && source[i + 1] === "/")) {
        out += source[i] === "\n" ? "\n" : " ";
        i += 1;
      }
      if (i < source.length) i += 2;
      continue;
    }
    out += ch;
    i += 1;
  }
  return out;
}

export function findWallClockHits(source: string, relPath: string): string[] {
  const stripped = stripCommentsPreservingLines(source);
  const hits: string[] = [];
  const lines = stripped.split("\n");
  for (let idx = 0; idx < lines.length; idx += 1) {
    if (WALL_CLOCK_RE.test(lines[idx]!)) {
      hits.push(`${relPath}:${idx + 1}`);
    }
  }
  return hits;
}

describe("Hive source modules never read the wall clock directly (AC1)", () => {
  it("walks real source files in both components/dashboard/hive and lib/hive", () => {
    const compFiles = walkSourceFiles(HIVE_COMPONENTS_DIR).map((f) =>
      path.relative(HIVE_COMPONENTS_DIR, f),
    );
    const libFiles = walkSourceFiles(HIVE_LIB_DIR).map((f) => path.relative(HIVE_LIB_DIR, f));
    // A walk that found nothing would pass the assertion below vacuously.
    expect(compFiles).toContain("HiveCssAgent.tsx");
    expect(compFiles).toContain("HiveAgentMap.tsx");
    expect(libFiles).toContain("toolActs.ts");
  });

  it("contains zero Date.now, performance.now, or argument-less new Date() outside comments", () => {
    const offenders: string[] = [];
    for (const [label, dir] of [
      ["components/dashboard/hive", HIVE_COMPONENTS_DIR],
      ["lib/hive", HIVE_LIB_DIR],
    ] as const) {
      for (const file of walkSourceFiles(dir)) {
        const rel = `${label}/${path.relative(dir, file)}`;
        const source = fs.readFileSync(file, "utf-8");
        offenders.push(...findWallClockHits(source, rel));
      }
    }
    expect(offenders).toEqual([]);
  });

  // Break-pass: verify the comment-stripper + regex catches aliases and preserves line numbers.
  it("catches bare references and whitespace variants while ignoring comments and dated constructors", () => {
    const sample = [
      "// Date.now() in a line comment is ignored (like toolActs.ts:170)",
      "/* performance.now()",
      "   new Date() in a block comment is ignored */",
      "const ok = new Date(now - 1000);",
      "const alias = performance.now;",
      "const direct = Date.now();",
      "const empty = new Date(  );",
    ].join("\n");

    expect(findWallClockHits(sample, "sample.ts")).toEqual([
      "sample.ts:5",
      "sample.ts:6",
      "sample.ts:7",
    ]);
  });
});
