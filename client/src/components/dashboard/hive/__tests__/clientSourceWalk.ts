// Not a suite: `jest.config.cjs` collects `__tests__/**\/*.(test|spec).(ts|tsx)`,
// so this module is a helper for the two deletion guards beside it
// (sceneRendererDeleted, pixiDependencyRemoved).
//
// Both guards ask questions about the whole of client/src, which is ~1600
// source files. The walk reads the tree ONCE into a module-scoped cache and
// every assertion queries that cache, so a suite pays the read a single time.
import fs from "node:fs";
import path from "node:path";

/** client/ — five levels above this directory. */
export const CLIENT_ROOT = path.resolve(__dirname, "../../../../..");
export const CLIENT_SRC = path.join(CLIENT_ROOT, "src");
export const HIVE_DIR = path.join(CLIENT_SRC, "components/dashboard/hive");

export interface SourceFile {
  /** Path relative to client/, e.g. `src/components/dashboard/hive/HiveCssFloor.tsx`. */
  relPath: string;
  text: string;
}

let cache: SourceFile[] | null = null;

function walk(dir: string, out: SourceFile[]): void {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walk(full, out);
    } else if (/\.(ts|tsx)$/.test(entry.name)) {
      out.push({
        relPath: path.relative(CLIENT_ROOT, full),
        text: fs.readFileSync(full, "utf8"),
      });
    }
  }
}

/** Every .ts/.tsx file under client/src, read once per suite. */
export function clientSources(): SourceFile[] {
  if (cache === null) {
    const out: SourceFile[] = [];
    walk(CLIENT_SRC, out);
    cache = out;
  }
  return cache;
}

// Only the forms that make a module RESOLVE: a bare mention in a comment or a
// forbidden-string list is not an import, and two of this ticket's guarantees
// (purity.test.ts's "pixi.js" literal, HiveSimulationPanel's doc comment) are
// exactly such mentions. Those are checked by name, not by this scan.
const SPECIFIER =
  /(?:\bfrom\s*|\bimport\s*\(\s*|\brequire\s*\(\s*|\bjest\.mock\s*\(\s*)["']([^"']+)["']/g;

/** Every module specifier a file actually imports, requires or mocks. */
export function moduleSpecifiers(text: string): string[] {
  return [...text.matchAll(SPECIFIER)].map((match) => match[1]);
}

/**
 * True for a specifier that resolves into a `scene/` directory, by any
 * spelling: `../scene/assets`, `./scene/x`, `.../hive/scene/OfficeFloor`.
 * False for `lib/hive/sceneTime`, which contains the substring `hive/scene`
 * and is an unrelated module this ticket does not touch.
 */
export function resolvesIntoScene(specifier: string): boolean {
  return /(?:^|\/)scene\//.test(specifier);
}
