import fs from "node:fs";
import path from "node:path";

import { HIVE_MANIFEST_DATA } from "../manifestData";
import { HIVE_SPRITE_URL_MAP } from "../spriteUrlMap";
import * as manifestsModule from "../manifests";

/**
 * lg-hive-office-2786 — the asset inventory invariant, in both directions.
 *
 * Spec artifact 2fa8b9a9 R1/R2/R4/R5. This file is the only check in the repository that a
 * Hive asset reference points at a file that exists: `.lefthook/scripts/` runs no client
 * build, CI has no build step, `jest.config.cjs` maps every `*.png` to `src/test/fileMock.ts`,
 * and `src/vite-env.d.ts` declares `module "*.png"`, so a dangling PNG import type-checks,
 * tests green and ships broken. `npx vite build` (C4) is the bundler's own answer and runs
 * once in the verify stage; this file is what keeps the property true afterwards.
 */

const HIVE_ASSETS_ROOT = path.resolve(__dirname, "../../../assets/hive");
const CLIENT_SRC_ROOT = path.resolve(__dirname, "../../..");
const ATTRIBUTION_PATH = path.join(HIVE_ASSETS_ROOT, "ATTRIBUTION.md");
const MANIFEST_JSON_DIR = path.join(HIVE_ASSETS_ROOT, "manifests");

/** R2 — the deletion census. Exactly these 40 paths, and nothing else, leave the tree. */
const DELETED_PATHS: readonly string[] = [
  "officeplace/floor.png",
  ...["planner_hq", "research", "coding", "testing", "deploy"].map((s) => `officeplace/stations/${s}.png`),
  ...["context", "diff"].map((a) => `officeplace/artifacts/${a}.png`),
  ...["waiting", "error"].map((e) => `officeplace/events/${e}.png`),
  ...[
    "boxes", "chair", "coffee", "couch", "desk-grey", "desk-wood", "fridge", "monitor",
    "painting", "plant-big", "plant-small", "shelf", "table-long", "toilet", "vending",
    "whiteboard", "window",
  ].map((p) => `officeplace/props/${p}.png`),
  ...[
    "burt", "cobel", "dwight", "dylan", "helly", "irving", "jim", "mark", "michael",
    "milchick", "ms_casey", "oscar", "pam",
  ].map((c) => `officeplace/cast/${c}.png`),
];

/**
 * R2 — the committed `.png` inventory this ticket leaves behind: 93 today minus the 40 above.
 * Spelled out rather than derived, so deleting a 41st file fails here instead of passing
 * quietly as "well, it isn't in the census either".
 */
const EXPECTED_REMAINING: readonly string[] = [
  ...["runeplace", "netplace", "starplace"].flatMap((skin) => [
    `${skin}/floor.png`,
    ...["worker", "planner", "implementer", "tester", "reviewer"].map((c) => `${skin}/agents/${c}.png`),
    ...["planner_hq", "research", "coding", "testing", "deploy"].map((s) => `${skin}/stations/${s}.png`),
    ...["context", "diff"].map((a) => `${skin}/artifacts/${a}.png`),
    ...["waiting", "error"].map((e) => `${skin}/events/${e}.png`),
  ]),
  ...["worker", "planner", "implementer", "tester", "reviewer"].map((c) => `officeplace/agents/${c}.png`),
  "officeplace/floor-bg.png",
  "officeplace/scenery.png",
  "source/warcraft_sheet.png",
];

/**
 * R5 site 5 — a committed image no live reference names is permitted only by being listed
 * here, with the reason. Deleting these two is lg-hive-office-3518; this ticket documents
 * them in ATTRIBUTION.md and deletes neither.
 */
const DOCUMENTED_UNUSED: Readonly<Record<string, string>> = {
  "officeplace/scenery.png": "the old baked bullpen bitmap, superseded by floor-bg.png — lg-hive-office-3518",
  "source/warcraft_sheet.png": "third-party spritesheet, licence unknown, referenced by nothing — lg-hive-office-3518",
};

/**
 * R5 site 4 — a real import or re-export statement naming a path under the hive asset
 * tree. Anchored to the start of a line and required to begin with `import`/`export`, so a
 * path quoted inside a comment or a string literal (this file's own prose included) is not
 * mistaken for a reference the bundler would resolve.
 */
const ASSET_IMPORT_RE =
  /^[ \t]*(?:import|export)\b[^;\n]*?\bfrom\s+["'][^"']*\/assets\/hive\/([^"']+)["']/gm;

function walkFiles(root: string, test: (name: string) => boolean): string[] {
  const out: string[] = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop()!;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "node_modules") stack.push(full);
      } else if (test(entry.name)) {
        out.push(full);
      }
    }
  }
  return out.sort();
}

/** Read the tree once, in a module-scoped fixture; text files are filtered before parsing. */
const TREE = (() => {
  const committedPngs = walkFiles(HIVE_ASSETS_ROOT, (n) => n.endsWith(".png"))
    .map((p) => path.relative(HIVE_ASSETS_ROOT, p).split(path.sep).join("/"))
    .sort();

  const sourceImports: { file: string; rel: string }[] = [];
  for (const file of walkFiles(CLIENT_SRC_ROOT, (n) => n.endsWith(".ts") || n.endsWith(".tsx"))) {
    const text = fs.readFileSync(file, "utf-8");
    // Skip before parsing: all but a handful of the tree's 1,600 files cannot match.
    if (!text.includes("assets/hive")) continue;
    for (const match of text.matchAll(ASSET_IMPORT_RE)) {
      sourceImports.push({ file: path.relative(CLIENT_SRC_ROOT, file), rel: match[1] });
    }
  }

  const manifestJson: { file: string; paths: string[] }[] = fs
    .readdirSync(MANIFEST_JSON_DIR)
    .filter((n) => n.endsWith(".json"))
    .sort()
    .map((name) => {
      const raw = JSON.parse(fs.readFileSync(path.join(MANIFEST_JSON_DIR, name), "utf-8"));
      return { file: name, paths: collectAssetPaths(raw) };
    });

  return {
    committedPngs,
    sourceImports,
    manifestJson,
    attribution: fs.readFileSync(ATTRIBUTION_PATH, "utf-8"),
  };
})();

/** Every string in a manifest that names a `.png`, at any depth. */
function collectAssetPaths(node: unknown): string[] {
  if (typeof node === "string") return node.endsWith(".png") ? [node] : [];
  if (Array.isArray(node)) return node.flatMap(collectAssetPaths);
  if (node && typeof node === "object") return Object.values(node).flatMap(collectAssetPaths);
  return [];
}

function exists(rel: string): boolean {
  return fs.existsSync(path.join(HIVE_ASSETS_ROOT, rel));
}

/**
 * R4 — the ATTRIBUTION.md entry matcher, fixed by the spec rather than by taste: a backticked
 * path or glob naming a `.png`, resolved against its section's skin heading
 * (`## The Officeplace (\`officeplace/\`)` scopes `agents/*.png` to `officeplace/agents/*.png`).
 */
const HEADING_RE = /^#{2,}\s+.*?\(`([a-z0-9_-]+)\/`\)/;
const ANY_HEADING_RE = /^#{2,}\s+/;
const BACKTICKED_RE = /`([^`]+)`/g;

interface AttributionEntry {
  token: string;
  scope: string;
  pattern: string;
}

function attributionEntries(markdown: string): AttributionEntry[] {
  const entries: AttributionEntry[] = [];
  let scope = "";
  for (const line of markdown.split("\n")) {
    if (ANY_HEADING_RE.test(line)) {
      scope = HEADING_RE.exec(line)?.[1] ?? "";
      continue;
    }
    for (const match of line.matchAll(BACKTICKED_RE)) {
      const token = match[1].trim();
      if (!token.endsWith(".png")) continue;
      const pattern = scope && !token.startsWith(`${scope}/`) ? `${scope}/${token}` : token;
      entries.push({ token, scope, pattern });
    }
  }
  return entries;
}

function globToRegExp(pattern: string): RegExp {
  const escaped = pattern.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, "[^/]*");
  return new RegExp(`^${escaped}$`);
}

const ATTRIBUTION_ENTRIES = attributionEntries(TREE.attribution);

describe("Hive asset inventory — the deletion census (C2, R2)", () => {
  it("has deleted exactly the 40 census files", () => {
    expect(DELETED_PATHS).toHaveLength(40);
    expect(DELETED_PATHS.filter(exists)).toEqual([]);
  });

  it("deletes nothing else under assets/hive", () => {
    // Both directions on one list: a 41st deletion and a file that should have gone
    // both fail here, and the diff names the path.
    expect(TREE.committedPngs).toEqual([...EXPECTED_REMAINING].sort());
  });

  it("leaves no deleted path named in assets/hive/manifests/*.json", () => {
    const offenders = TREE.manifestJson.flatMap(({ file, paths }) =>
      paths.filter((p) => DELETED_PATHS.includes(p)).map((p) => `${file} → ${p}`),
    );
    expect(offenders).toEqual([]);
  });
});

describe("Hive asset inventory — no reference to a file that is not on disk (C3, R5)", () => {
  // Site 1. A path the map keys but no longer ships is exactly the dangling import that
  // type-checks and 404s at runtime.
  it("site 1: every HIVE_SPRITE_URL_MAP key is a committed file", () => {
    const keys = Object.keys(HIVE_SPRITE_URL_MAP);
    expect(keys.length).toBeGreaterThan(0);
    expect(keys.filter((key) => !exists(key)).sort()).toEqual([]);
  });

  // Site 2. The live manifest data — not the JSON — is what resolveSkinSprites reads.
  it("site 2: every path in HIVE_MANIFEST_DATA is a committed file", () => {
    const dangling = Object.entries(HIVE_MANIFEST_DATA).flatMap(([skin, manifest]) =>
      collectAssetPaths(manifest)
        .filter((rel) => !exists(rel))
        .map((rel) => `${skin} → ${rel}`),
    );
    expect(dangling).toEqual([]);
  });

  it("site 3: every path in assets/hive/manifests/*.json is a committed file", () => {
    expect(TREE.manifestJson.map((m) => m.file)).toEqual([
      "netplace.json", "officeplace.json", "runeplace.json", "starplace.json",
    ]);
    const dangling = TREE.manifestJson.flatMap(({ file, paths }) =>
      paths.filter((rel) => !exists(rel)).map((rel) => `${file} → ${rel}`),
    );
    expect(dangling).toEqual([]);
  });

  it("site 4: every assets/hive import under client/src resolves to a committed file", () => {
    expect(TREE.sourceImports.length).toBeGreaterThan(0);
    const dangling = TREE.sourceImports
      .filter(({ rel }) => !exists(rel))
      .map(({ file, rel }) => `${file} → ${rel}`)
      .sort();
    expect(dangling).toEqual([]);
  });

  // Site 5, the reverse direction: an asset that outlives its last reference. Without this
  // half the suite passes over 40 orphaned files that nobody imports any more.
  it("site 5: every committed png is referenced, or listed as a documented unused file", () => {
    const referenced = new Set<string>([
      ...Object.keys(HIVE_SPRITE_URL_MAP),
      ...Object.values(HIVE_MANIFEST_DATA).flatMap((m) => collectAssetPaths(m)),
      ...TREE.manifestJson.flatMap((m) => m.paths),
      ...TREE.sourceImports.map((i) => i.rel),
    ]);
    const orphans = TREE.committedPngs.filter(
      (rel) => !referenced.has(rel) && !(rel in DOCUMENTED_UNUSED),
    );
    expect(orphans).toEqual([]);
  });

  it("names a reason for every documented unused file, and documents no file that is gone", () => {
    // A permit list nobody prunes becomes the place dangling assets hide.
    for (const [rel, reason] of Object.entries(DOCUMENTED_UNUSED)) {
      expect(reason.trim().length).toBeGreaterThan(20);
      expect(TREE.committedPngs).toContain(rel);
    }
  });
});

describe("Hive asset inventory — ATTRIBUTION.md, both directions (C1, C6, R1, R4)", () => {
  it("parses at least one entry per committed skin directory", () => {
    // Guards the matcher itself: a regex that matches nothing would make both
    // directions below vacuous in opposite ways.
    expect(ATTRIBUTION_ENTRIES.length).toBeGreaterThan(0);
    const scopes = new Set(ATTRIBUTION_ENTRIES.map((e) => e.scope).filter(Boolean));
    expect([...scopes].sort()).toEqual(
      expect.arrayContaining(["netplace", "officeplace", "runeplace", "starplace"]),
    );
  });

  it("covers every committed png with a source and a licence entry", () => {
    const matchers = ATTRIBUTION_ENTRIES.map((e) => globToRegExp(e.pattern));
    const undocumented = TREE.committedPngs.filter((rel) => !matchers.some((re) => re.test(rel)));
    expect(undocumented).toEqual([]);
  });

  it("documents source/warcraft_sheet.png and officeplace/scenery.png, which have no row today", () => {
    // R1's named additions, and the live proof that the "every file is documented"
    // direction above is not vacuous.
    const matchers = ATTRIBUTION_ENTRIES.map((e) => globToRegExp(e.pattern));
    for (const rel of ["source/warcraft_sheet.png", "officeplace/scenery.png"]) {
      expect(matchers.filter((re) => re.test(rel))).not.toHaveLength(0);
    }
  });

  it("accounts for each skin separately — no entry spans two asset directories", () => {
    // BREAK PASS. "Every committed png is covered" is satisfied by a single root-scope
    // `*.png` entry saying "all AI generated", which documents nothing and would survive
    // every other assertion in this describe. An entry may only speak for the directory its
    // section is about.
    const spanning = ATTRIBUTION_ENTRIES.map((entry) => {
      const re = globToRegExp(entry.pattern);
      const dirs = new Set(
        TREE.committedPngs.filter((rel) => re.test(rel)).map((rel) => rel.split("/")[0]),
      );
      return dirs.size > 1 ? `${entry.token} (as ${entry.pattern}) covers ${[...dirs].sort().join(", ")}` : "";
    }).filter(Boolean);
    expect(spanning).toEqual([]);
  });

  it("carries no entry naming a path that is not committed", () => {
    const stale = ATTRIBUTION_ENTRIES.filter((entry) => {
      const re = globToRegExp(entry.pattern);
      return !TREE.committedPngs.some((rel) => re.test(rel));
    }).map((entry) => `${entry.token} (as ${entry.pattern})`);
    expect([...new Set(stale)].sort()).toEqual([]);
  });

  it("states the real licence for officeplace/scenery.png — a LimeZu tile bake, not project art", () => {
    // AC1 asks for "a source and a licence", which a WRONG row does not supply. scenery.png
    // is written by `scripts/hive/bake_office_scenery.py`, which composites munder-difflin's
    // `office-tileset.png` / `a5-office-floors-walls.png` / `interiors.png` — the same LimeZu
    // tilesets, non-commercial only, whose 40 crops this ticket deleted. The image is a
    // 544x352 = 34x22 bake at 16px tiles and visibly carries the deleted desk, chair,
    // monitor, plant and vending props. Claiming it as "Generated for this project" asserts
    // a licence this repository does not hold, in the public tree this ticket exists to clean.
    const row = TREE.attribution
      .split("\n")
      .find((line) => line.includes("`scenery.png`") || line.includes("`officeplace/scenery.png`"));
    expect(row).toBeDefined();
    const text = (row as string).toLowerCase();
    expect(text).toContain("limezu");
    expect(text).toContain("non-commercial");
    expect(text).not.toContain("generated for this project");
  });

  it("states a licence for the third-party spritesheet, explicitly as unknown", () => {
    // AC1 permits "unknown" but not silence: the file is JPEG data under a .png name with
    // no recorded source, and an entry that omits the licence column reads as licensed.
    const section = TREE.attribution.slice(TREE.attribution.indexOf("warcraft_sheet.png"));
    expect(section.slice(0, 400).toLowerCase()).toContain("unknown");
  });
});

describe("Hive asset inventory — the manifest invariant has no copy officeplace violates (R3)", () => {
  it("leaves assertManifestCoverage either declaration-aware or deleted", () => {
    // manifests.ts:12 is a second, unconditional copy of the coverage invariant with no
    // callers in the tree. Left as it is, officeplace violates it the moment the manifest
    // stops declaring stations/artifacts/events — a red invariant nobody runs. Either it
    // becomes declaration-aware and this test is its caller, or it goes.
    const api = manifestsModule as unknown as Record<string, unknown>;
    const assertCoverage = api.assertManifestCoverage;
    if (typeof assertCoverage !== "function") return;
    expect(() => (assertCoverage as () => void)()).not.toThrow();
  });

  it("if assertManifestCoverage survives, it still refuses an INCOMPLETE declared group", () => {
    // BREAK PASS. "Declaration-aware" is also satisfied by emptying the function body, and
    // a no-op passes the case above. If the invariant stays in the tree it has to still
    // catch the thing it was written for: a group a skin declares but does not fill.
    const api = manifestsModule as unknown as Record<string, unknown>;
    const assertCoverage = api.assertManifestCoverage;
    if (typeof assertCoverage !== "function") return;

    // `stations` is optional on the type now (an omitted group is a declaration, not a
    // gap); runeplace declares it, which is why the INCOMPLETE case is asserted there.
    const stations = HIVE_MANIFEST_DATA.runeplace.stations;
    expect(stations).toBeDefined();
    const declared = stations as Record<string, string>;
    const original = declared.coding;
    delete declared.coding;
    try {
      expect(() => (assertCoverage as () => void)()).toThrow();
    } finally {
      declared.coding = original;
    }
    expect(() => (assertCoverage as () => void)()).not.toThrow();
  });
});

describe("Hive asset inventory — BREAK PASS on the inventory's own guards", () => {
  /** The committed paths, in the exact case the filesystem holds them. */
  const COMMITTED = new Set(TREE.committedPngs);

  /** Every reference site 1-4 as `where → path`, so a failure names the file it came from. */
  function allReferences(): { where: string; rel: string }[] {
    return [
      ...Object.keys(HIVE_SPRITE_URL_MAP).map((rel) => ({ where: "HIVE_SPRITE_URL_MAP", rel })),
      ...Object.entries(HIVE_MANIFEST_DATA).flatMap(([skin, manifest]) =>
        collectAssetPaths(manifest).map((rel) => ({ where: `HIVE_MANIFEST_DATA.${skin}`, rel })),
      ),
      ...TREE.manifestJson.flatMap(({ file, paths }) => paths.map((rel) => ({ where: file, rel }))),
      ...TREE.sourceImports.map(({ file, rel }) => ({ where: file, rel })),
    ];
  }

  it("resolves every reference case-sensitively, not merely through fs.existsSync", () => {
    // WEAKNESS THIS KILLS. Sites 1-4 above assert `fs.existsSync`, and the development
    // machine is macOS on case-insensitive APFS: `fs.existsSync` returns TRUE today for
    // `officeplace/Floor-BG.png`, a file that does not exist. A wrong-case reference —
    // from a rename, a codemod, or a hand-typed map key — passes every existence check
    // here and 404s on a case-sensitive runner and in `npx vite build`, which is exactly
    // the dangling-reference class R5 forbids and the one no gate in this repo would see.
    // Set membership over the real directory listing is case-sensitive wherever it runs.
    expect(COMMITTED.size).toBeGreaterThan(0);
    const wrongCase = allReferences()
      .filter(({ rel }) => !COMMITTED.has(rel))
      .map(({ where, rel }) => `${where} → ${rel}`)
      .sort();
    expect(wrongCase).toEqual([]);
  });

  it("proves the site-4 scan still reaches spriteUrlMap.ts, the only file that imports art", () => {
    // WEAKNESS THIS KILLS. Site 4 guards itself with `sourceImports.length > 0`, and
    // `spriteUrlMap.ts` is the ONLY file in `client/src` that imports a hive asset — so a
    // regex that silently stopped matching it would drop site 4 to zero references and
    // fail that guard loudly, but any single surviving match anywhere would hide it. Worse,
    // a reformat that wrapped one import across two lines would drop just that one: the
    // pattern is single-line by construction (`[^;\n]*?`). Pin the scan to the file it
    // exists for.
    const inMap = TREE.sourceImports.filter(({ file }) => file.endsWith("lib/hive/spriteUrlMap.ts"));
    expect(inMap.length).toBeGreaterThan(0);
    expect(new Set(TREE.sourceImports.map((i) => i.file))).toEqual(new Set([inMap[0].file]));
  });

  it("maps exactly the assets it imports — no orphan import, no hand-typed key", () => {
    // WEAKNESS THIS KILLS. "Every key exists" and "every import exists" are both satisfied
    // while the two disagree: an import left behind after its map entry went (dead weight
    // the bundler still emits), or a map key written as a string literal that no import
    // backs (which resolves to a path vite never hashed, so it 404s in the built app while
    // existing on disk under test). The seam this ticket turns on is that the map and the
    // imports are the same set.
    const imported = new Set(
      TREE.sourceImports
        .filter(({ file }) => file.endsWith("lib/hive/spriteUrlMap.ts"))
        .map(({ rel }) => rel),
    );
    expect(imported.size).toBeGreaterThan(0);
    expect([...imported].sort()).toEqual(Object.keys(HIVE_SPRITE_URL_MAP).sort());
  });

  it("holds no deleted path anywhere in the four reference sites, under any case", () => {
    // The census direction, stated against the references rather than against the disk:
    // `DELETED_PATHS.filter(exists)` says the FILES are gone; this says nothing still
    // asks for them. A map entry pointing at a deleted path would otherwise be caught
    // only by site 1's existence check, which is the case-insensitive one above.
    const deleted = new Set(DELETED_PATHS.map((p) => p.toLowerCase()));
    const offenders = allReferences()
      .filter(({ rel }) => deleted.has(rel.toLowerCase()))
      .map(({ where, rel }) => `${where} → ${rel}`)
      .sort();
    expect(offenders).toEqual([]);
  });
});
