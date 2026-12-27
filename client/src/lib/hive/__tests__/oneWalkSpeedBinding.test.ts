/**
 * Walk speed is declared once (criterion 9, spec R3).
 *
 * `agentMotion.ts:12 TILE_SPEED` and `useFloorMotion.ts:34 FLOOR_WALK_IN_TILES_PER_S`
 * are two exports answering one question, both 4.5. They collapse into one and every
 * reader migrates in the same change, with no shim and no re-export alias.
 *
 * This deliberately does NOT count `4.5` literals. The plan's step-1 success criterion
 * asked for exactly one, which is false by construction: `agentMap.ts:78` and `:127`
 * carry 4.5 inside SVG path data (`M-5 4.5L0 -5L6 3.5...`) and the test asserting the
 * constant's value carries it too (spec R3). The question is whether a SECOND binding
 * is declared, which is a different question with a different answer.
 */

import fs from "node:fs";
import path from "node:path";

import {
  HIVE_WALK_OUT_TILES_PER_S,
  HIVE_WALK_STRIDE_TILES,
  HIVE_WALK_TILES_PER_S,
} from "../speed";

const CLIENT_SRC = path.resolve(__dirname, "../../..");
const HIVE_LIB = path.resolve(__dirname, "..");
const HIVE_COMPONENTS = path.resolve(__dirname, "../../../components/dashboard/hive");

interface SourceFile {
  relPath: string;
  text: string;
}

/**
 * Every .ts/.tsx under the two trees the criterion names, read ONCE for the suite.
 * Tests and this file itself are excluded: a test that asserts the constant's value
 * necessarily mentions it, and a scan that counted itself could never go green.
 */
let cache: SourceFile[] | null = null;
function hiveSources(): SourceFile[] {
  if (cache !== null) return cache;
  const out: SourceFile[] = [];
  const visit = (dir: string): void => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name === "__tests__") continue;
        visit(full);
        continue;
      }
      if (!/\.tsx?$/.test(entry.name)) continue;
      out.push({ relPath: path.relative(CLIENT_SRC, full), text: fs.readFileSync(full, "utf8") });
    }
  };
  visit(HIVE_LIB);
  visit(HIVE_COMPONENTS);
  cache = out;
  return out;
}

/** A top-level declaration of `name`, exported or not, in any of the three spellings. */
function declarationsOf(name: string): string[] {
  const pattern = new RegExp(String.raw`(?:^|\n)\s*(?:export\s+)?(?:const|let|var|function)\s+${name}\b`);
  return hiveSources()
    .filter((file) => pattern.test(file.text))
    .map((file) => file.relPath);
}

describe("one walk-speed binding (criterion 9, R3)", () => {
  it("exports the one walk-in speed, at the value both old constants carried", () => {
    expect(HIVE_WALK_TILES_PER_S).toBe(4.5);
  });

  it("derives walking out from it rather than declaring a second number", () => {
    // Leaving is brisker than arriving (the old FLOOR_WALK_OUT_TILES_PER_S = 6.75).
    // Derived, so changing the office's pace changes both.
    expect(HIVE_WALK_OUT_TILES_PER_S).toBeCloseTo(HIVE_WALK_TILES_PER_S * 1.5, 9);
    expect(HIVE_WALK_OUT_TILES_PER_S).toBeGreaterThan(HIVE_WALK_TILES_PER_S);
  });

  it("declares the stride beside it, which is the other half of the same value (R5)", () => {
    expect(HIVE_WALK_STRIDE_TILES).toBeGreaterThan(0);
  });

  it("declares the one binding in exactly one module", () => {
    expect(declarationsOf("HIVE_WALK_TILES_PER_S")).toHaveLength(1);
  });

  it("has removed both former names, with no re-export alias standing in", () => {
    // Internal posture: no shim, no deprecation window. An alias would keep every
    // reader compiling and leave two answers to one question, which is the defect.
    expect(declarationsOf("TILE_SPEED")).toEqual([]);
    expect(declarationsOf("FLOOR_WALK_IN_TILES_PER_S")).toEqual([]);
    const mentions = hiveSources().filter(
      (file) => /\bTILE_SPEED\b/.test(file.text) || /\bFLOOR_WALK_IN_TILES_PER_S\b/.test(file.text),
    );
    expect(mentions.map((file) => file.relPath)).toEqual([]);
  });

  it("declares no second walk-speed binding under either tree", () => {
    // The real criterion: any OTHER identifier that reads as a walking speed is a
    // second answer, whatever it is spelled. Matches a declaration whose name
    // mentions walking and a per-tile or per-second rate.
    const second = hiveSources().flatMap((file) => {
      const found = [
        ...file.text.matchAll(
          /(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*[:=]/g,
        ),
      ]
        .map((match) => match[1]!)
        .filter(
          (name) =>
            /WALK|TILE_SPEED|TILES_PER_S/i.test(name) &&
            /SPEED|TILES_PER_S|PER_SECOND/i.test(name) &&
            name !== "HIVE_WALK_TILES_PER_S" &&
            name !== "HIVE_WALK_OUT_TILES_PER_S",
        );
      return found.map((name) => `${file.relPath}: ${name}`);
    });
    expect(second).toEqual([]);
  });

  it("read the trees it claims to have read", () => {
    // A walk that silently found nothing would pass every assertion above. The
    // floor's own modules are the proof the scan reached them.
    const paths = hiveSources().map((file) => file.relPath);
    expect(paths).toContain(path.join("components", "dashboard", "hive", "useFloorMotion.ts"));
    expect(paths).toContain(path.join("components", "dashboard", "hive", "HiveCssAgent.tsx"));
    expect(paths).toContain(path.join("lib", "hive", "agentMotion.ts"));
    expect(paths).toContain(path.join("lib", "hive", "speed.ts"));
    expect(paths.length).toBeGreaterThan(20);
  });
});
