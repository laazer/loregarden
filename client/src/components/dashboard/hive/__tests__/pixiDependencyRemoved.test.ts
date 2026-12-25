// lg-hive-office-3496 (R5) — pixi.js existed in this client for exactly one
// reason: the Pixi renderer under components/dashboard/hive/scene/. With that
// directory deleted the package is an unused dependency, and its last
// consumers are the jest mock and the moduleNameMapper entry that points at it.
// Lives beside the deletion guard because the dependency's only cause is here.
import fs from "node:fs";
import path from "node:path";

import { CLIENT_ROOT, CLIENT_SRC } from "./clientSourceWalk";

const PACKAGE_JSON = path.join(CLIENT_ROOT, "package.json");
const PACKAGE_LOCK = path.join(CLIENT_ROOT, "package-lock.json");
const PIXI_MOCK = path.join(CLIENT_SRC, "test/pixiMock.ts");
// Path segments kept apart, and phrased without "lib" immediately followed by
// "/construction", so this file's own text never matches noRenderedSurface's
// (UX-1) importer scan and gets flagged as a false-positive importer of the
// construction library.
const PURITY_TEST = path.join(CLIENT_SRC, "lib", "construction", "__tests__", "purity.test.ts");

function readJson(file: string): Record<string, unknown> {
  return JSON.parse(fs.readFileSync(file, "utf8")) as Record<string, unknown>;
}

describe("pixi.js is no longer a client dependency (R5)", () => {
  // BREAK: moving the entry from `dependencies` to `devDependencies` removes it
  // from the obvious place and keeps it installed. Every section is checked.
  it("appears in no dependency section of client/package.json", () => {
    const manifest = readJson(PACKAGE_JSON);
    const sections = [
      "dependencies",
      "devDependencies",
      "peerDependencies",
      "optionalDependencies",
    ];
    const offenders: string[] = [];
    for (const section of sections) {
      const entries = (manifest[section] ?? {}) as Record<string, string>;
      for (const name of Object.keys(entries)) {
        if (name === "pixi.js" || name.startsWith("@pixi/")) offenders.push(`${section}.${name}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  // BREAK: editing package.json alone leaves the lock still resolving the
  // package, so a plain `npm ci` reinstalls it. @pixi/colord is pixi's only
  // transitive dependency and goes with it.
  it("resolves neither pixi.js nor @pixi/colord in client/package-lock.json", () => {
    const lock = readJson(PACKAGE_LOCK);
    const packages = (lock.packages ?? {}) as Record<string, { name?: string }>;
    const resolved = Object.keys(packages).filter((key) => /(^|\/)(pixi\.js|@pixi\/)/.test(key));
    expect(resolved).toEqual([]);
    // Line-scoped, not `not.toContain` over the whole 450 KB file: a failure
    // must name the lines, not print the lock.
    const mentions = fs
      .readFileSync(PACKAGE_LOCK, "utf8")
      .split("\n")
      .map((line, index) => [index + 1, line] as const)
      .filter(([, line]) => line.includes("pixi"))
      .map(([number, line]) => `${number}: ${line.trim()}`);
    expect(mentions).toEqual([]);
  });

  it("has deleted client/src/test/pixiMock.ts", () => {
    expect(fs.existsSync(PIXI_MOCK)).toBe(false);
  });

  // BREAK: leaving the mapper behind is invisible — and worse than noise. With
  // the package uninstalled, the mapper is what would let a reintroduced
  // `import "pixi.js"` resolve under jest while failing the real build.
  it("maps no pixi.js module in client/jest.config.cjs", () => {
    // require: jest.config.cjs is CommonJS.
    const config = require(path.join(CLIENT_ROOT, "jest.config.cjs")) as {
      moduleNameMapper?: Record<string, string>;
    };
    const offenders = Object.keys(config.moduleNameMapper ?? {}).filter((pattern) =>
      pattern.includes("pixi"),
    );
    expect(offenders).toEqual([]);
  });

  // BREAK: a sweep for "every pixi reference" takes this one too. It is a
  // GUARD, not a consumer: the string is an element of purity.test.ts's
  // `forbidden` list, asserting the construction library (under lib/) imports
  // no renderer. It reads source text and never imports the package, so it
  // keeps passing once pixi.js is uninstalled.
  it("keeps the pixi.js forbidden-string guard in the construction library's purity test", () => {
    expect(fs.existsSync(PURITY_TEST)).toBe(true);
    expect(fs.readFileSync(PURITY_TEST, "utf8")).toContain('"pixi.js",');
  });
});
