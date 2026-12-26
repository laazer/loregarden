// lg-hive-office-3496 — the unmounted Pixi renderer under
// components/dashboard/hive/scene/ is deleted, every reader of it goes with it,
// and the two guarantees that must SURVIVE the deletion (noWhiteTexture's
// zero-Texture.WHITE assertion, R4/D11; the CSS-only floor's doc comment) stay
// honest. Structural, because nothing here is observable at runtime: a deleted
// directory has no behaviour to render.
import fs from "node:fs";
import path from "node:path";

import {
  CLIENT_SRC,
  HIVE_DIR,
  clientSources,
  moduleSpecifiers,
  resolvesIntoScene,
} from "./clientSourceWalk";

const SCENE_DIR = path.join(HIVE_DIR, "scene");
const NO_WHITE_TEXTURE = path.join(HIVE_DIR, "__tests__/noWhiteTexture.test.ts");
// lg-hive-workplace-900 deleted the per-ticket panel; the CSS-only claim it
// carried now sits on the floor itself, which is where this guard reads it.
const FLOOR = path.join(HIVE_DIR, "HiveCssFloor.tsx");

/** Every `path.join("a", "b")` whose arguments are all string literals. */
function literalPathJoins(source: string): string[] {
  return [...source.matchAll(/path\.join\(\s*("[^"]+"(?:\s*,\s*"[^"]+")*)\s*\)/g)].map((match) => {
    const parts = match[1].split(",").map((part) => part.trim().slice(1, -1));
    return path.join(...parts);
  });
}

/** Every string literal handed to `toContain(...)`. */
function toContainLiterals(source: string): string[] {
  return [...source.matchAll(/toContain\(\s*"([^"]+)"\s*\)/g)].map((m) => m[1]);
}

/** The `/** … *\/` block immediately above `export function HiveCssFloor`. */
function panelDocComment(source: string): string {
  const before = source.slice(0, source.indexOf("export function HiveCssFloor"));
  const blocks = [...before.matchAll(/\/\*\*[\s\S]*?\*\//g)];
  return blocks.length === 0 ? "" : blocks[blocks.length - 1][0];
}

describe("the unmounted Pixi Hive renderer is deleted (R1, R2, R4)", () => {
  // BREAK: a change that deletes five of the six modules, or leaves the
  // directory behind empty, passes any per-file check. Only the directory's
  // own absence kills both.
  it("leaves no components/dashboard/hive/scene directory at all", () => {
    expect(fs.existsSync(SCENE_DIR)).toBe(false);
  });

  it("leaves no file under client/src importing a scene/ module, by any spelling", () => {
    const offenders: string[] = [];
    for (const file of clientSources()) {
      for (const specifier of moduleSpecifiers(file.text)) {
        if (resolvesIntoScene(specifier)) offenders.push(`${file.relPath} imports ${specifier}`);
      }
    }
    expect(offenders.sort()).toEqual([]);
  });

  // BREAK: commenting the imports out, or `it.skip`-ing the bodies, leaves a
  // dead reader on disk that the import scan above can no longer see. The
  // census is "every reader present in the tree you hold" (R4), so the files
  // themselves must be gone — sceneAssetsDeclared.test.tsx included, which
  // arrives only if sibling lg-hive-office-2786 lands first.
  it("leaves none of the test files that read scene/ modules on disk", () => {
    const readers = [
      "CharacterSettle.test.ts",
      "sceneAssets.test.tsx",
      "sceneAssetsDeclared.test.tsx",
    ];
    const present = readers.filter((name) => fs.existsSync(path.join(HIVE_DIR, "__tests__", name)));
    expect(present).toEqual([]);
  });

  // BREAK: a change that relocates the renderer under hive/ rather than
  // deleting it satisfies every assertion above. Nothing under client/src may
  // import pixi.js once the dependency is gone (R5's behavioural half).
  it("leaves no file under client/src importing pixi.js", () => {
    const offenders = clientSources()
      .filter((file) => moduleSpecifiers(file.text).includes("pixi.js"))
      .map((file) => file.relPath);
    expect(offenders.sort()).toEqual([]);
  });

  // BREAK: "no scene/ directory" is also satisfied by deleting more than the
  // ticket asks for — the whole hive directory, or lib/hive/pathfinding.ts
  // mistaken for the scene/ re-export wrapper of the same name. Everything the
  // out_of_scope list protects is pinned here, including the shared import that
  // keeps lib/hive/pathfinding.ts app-reachable (R1's "must not move the
  // ts_unreachable finding rather than remove it").
  it("keeps the shipped CSS renderer and every shared lib/hive module", () => {
    const survivors = [
      "components/dashboard/hive/HiveCssFloor.tsx",
      "components/dashboard/hive/HiveCssAgent.tsx",
      "components/dashboard/hive/HiveSprite.tsx",
      "lib/hive/pathfinding.ts",
      "lib/hive/spriteUrls.ts",
      "lib/hive/spriteUrlMap.ts",
      "lib/hive/manifests.ts",
      "lib/hive/roleMap.ts",
      "lib/hive/skins.ts",
      "lib/hive/worldModel.ts",
      "lib/hive/spriteLoadFailures.ts",
      "lib/hive/sceneTime.ts",
    ];
    const missing = survivors.filter((rel) => !fs.existsSync(path.join(CLIENT_SRC, rel)));
    expect(missing).toEqual([]);
    const agentMotion = fs.readFileSync(path.join(CLIENT_SRC, "lib/hive/agentMotion.ts"), "utf8");
    expect(agentMotion).toContain('from "./pathfinding"');
  });
});

describe("noWhiteTexture.test.ts survives the deletion, rewritten (R3)", () => {
  // BREAK: deleting the file is the cheapest way to make the deletion green,
  // and it silently drops another ticket's landed R4/D11 guarantee.
  it("still exists as a file", () => {
    expect(fs.existsSync(NO_WHITE_TEXTURE)).toBe(true);
  });

  // BREAK: the vacuity guard can be "fixed" by replacing it with a length
  // check, or by anchoring on a path that no longer exists (which is the same
  // red test under a new name). Each anchor must be a real surviving file.
  it("anchors its vacuity guard only on hive files that exist outside scene/", () => {
    const source = fs.readFileSync(NO_WHITE_TEXTURE, "utf8");
    const anchors = [...literalPathJoins(source), ...toContainLiterals(source)];
    expect(anchors.length).toBeGreaterThanOrEqual(2);
    const broken = anchors.filter(
      (anchor) =>
        anchor.split(path.sep).includes("scene") || !fs.existsSync(path.join(HIVE_DIR, anchor)),
    );
    expect(broken).toEqual([]);
  });

  // BREAK: with scene/* gone the zero-Texture.WHITE assertion is trivially
  // true, which reads as an invitation to weaken or drop it. It guards a
  // REINTRODUCTION, so the assertion and its recursive walk stay as they are.
  it("keeps its zero-Texture.WHITE test and its recursive walk unchanged", () => {
    const source = fs.readFileSync(NO_WHITE_TEXTURE, "utf8");
    expect(source).toContain('it("contains zero occurrences of Texture.WHITE"');
    expect(source).toContain("expect(offenders).toEqual([]);");
    expect(source).toContain("results.push(...walkSourceFiles(full));");
    expect(source).toContain('if (entry.name === "__tests__") continue;');
  });
});

describe("the floor's doc comment stops pointing at hive/scene (R6)", () => {
  // The scan in R2 cannot see this: the comment spells the path with a
  // trailing space (`hive/scene for a later opt-in`), not as a specifier.
  it("no longer claims Pixi scene code remains under hive/scene", () => {
    const comment = panelDocComment(fs.readFileSync(FLOOR, "utf8"));
    expect(comment).not.toContain("hive/scene");
  });

  // BREAK: deleting the whole doc comment also removes the claim. What the
  // comment says that is still TRUE — the floor is CSS-only so the Dashboard
  // critical path cannot hang on WebGL init — must survive the edit.
  it("keeps the CSS-only, no-WebGL-on-the-critical-path rationale", () => {
    const comment = panelDocComment(fs.readFileSync(FLOOR, "utf8"));
    expect(comment).toContain("CSS-only");
    expect(comment).toContain("WebGL");
  });
});
