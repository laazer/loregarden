/**
 * Production-exclusion & single-call-site structural tests (R-G G1, R-A A2).
 *
 * Walks the real import graph from `client/index.html`'s module script (`src/main.tsx`),
 * following static imports/re-exports, side-effect imports, and dynamic `import(...)`.
 */

import fs from "node:fs";
import path from "node:path";

const CLIENT_ROOT = path.resolve(__dirname, "../../../..");
const SRC_ROOT = path.join(CLIENT_ROOT, "src");

const EXTENSIONS = [".ts", ".tsx", ".js", ".jsx", ".json"];

const SPECIFIER_RE =
  /(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)/g;

function resolveRelative(fromFile: string, spec: string): string | null {
  if (!spec.startsWith(".")) return null;
  const base = path.resolve(path.dirname(fromFile), spec);
  if (fs.existsSync(base) && fs.statSync(base).isFile()) return base;
  for (const ext of EXTENSIONS) {
    if (fs.existsSync(base + ext)) return base + ext;
  }
  for (const ext of EXTENSIONS) {
    const idx = path.join(base, `index${ext}`);
    if (fs.existsSync(idx)) return idx;
  }
  return null;
}

function walkGraph(entryFile: string): Set<string> {
  const visited = new Set<string>();
  const queue = [entryFile];
  while (queue.length > 0) {
    const file = queue.pop()!;
    if (visited.has(file)) continue;
    visited.add(file);
    if (!/\.(?:ts|tsx|js|jsx)$/.test(file)) continue;
    const text = fs.readFileSync(file, "utf8");
    SPECIFIER_RE.lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = SPECIFIER_RE.exec(text)) !== null) {
      const spec = match[1] ?? match[2];
      if (!spec) continue;
      const target = resolveRelative(file, spec);
      if (target && !visited.has(target)) {
        queue.push(target);
      }
    }
  }
  return visited;
}

function walkTsFiles(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__tests__") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walkTsFiles(full, out);
    } else if (/\.(?:ts|tsx)$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

describe("R-G: production bundle excludes gallery and fixtures (G1)", () => {
  it("index.html has one module script and its import graph reaches HiveRunsMap but nothing in src/dev/ or src/test/", () => {
    const indexHtml = fs.readFileSync(path.join(CLIENT_ROOT, "index.html"), "utf8");
    const moduleScripts = [...indexHtml.matchAll(/<script\b[^>]*type=["']module["'][^>]*src=["']([^"']+)["']/g)];
    expect(moduleScripts).toHaveLength(1);

    const entrySrc = moduleScripts[0][1].replace(/^\//, "");
    const entryFile = path.join(CLIENT_ROOT, entrySrc);
    expect(fs.existsSync(entryFile)).toBe(true);

    const reached = walkGraph(entryFile);
    const relPaths = [...reached].map((p) => path.relative(CLIENT_ROOT, p).replace(/\\/g, "/"));

    // Positive control: proves the walker actually traversed into the Hive map tree.
    expect(relPaths).toContain("src/components/dashboard/hive/HiveRunsMap.tsx");

    // Negative assertions: zero dev or test modules in the production graph.
    const leaked = relPaths.filter((p) => p.startsWith("src/dev/") || p.startsWith("src/test/"));
    expect(leaked).toEqual([]);
  });

  it("vite.config.ts does not add rollupOptions or hive-gallery to the production build", () => {
    const viteConfig = fs.readFileSync(path.join(CLIENT_ROOT, "vite.config.ts"), "utf8");
    expect(viteConfig).not.toContain("rollupOptions");
    expect(viteConfig).not.toContain("hive-gallery");
  });
});

describe("R-A: single non-test buildToolActs call site (A2)", () => {
  it("calls buildToolActs only in HiveRunsMap.tsx outside tests and toolActs.ts", () => {
    const callers = walkTsFiles(SRC_ROOT)
      .filter((f) => {
        const rel = path.relative(SRC_ROOT, f).replace(/\\/g, "/");
        if (rel === "lib/hive/toolActs.ts") return false;
        return /\bbuildToolActs\(/.test(fs.readFileSync(f, "utf8"));
      })
      .map((f) => path.relative(SRC_ROOT, f).replace(/\\/g, "/"));

    expect(callers).toEqual(["components/dashboard/hive/HiveRunsMap.tsx"]);
  });
});
