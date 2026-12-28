// UX-1 — this ticket renders nothing, and must not acquire a rendered surface.
//
// The criterion is checked rather than reasoned: at HEAD `2b7c0ab2b`
// `grep -rl "lib/construction" client/src` returns nothing, and
// `client/src/lib/construction/index.ts:1` carries
// `// kept-for: lg-construction-view-2896`. That marker is what the
// `ts-unreachable` gate reads, and it is also the whole of UX-1's enforcement:
// the moment a page or a component imports this directory, the gate stops
// failing and the marker has to come off — so the marker's presence IS the
// claim "nothing draws this yet", and this file turns it into a test.
//
// The construction tab's loading, empty, error, in-flight and keyboard states,
// the archetype's rendered look, the re-choose control's placement and its
// motion all belong to lg-construction-view-2896.
//
// What this file CANNOT check is the other half of UX-1, "a diff in
// `client/src/pages` or `client/src/components` fails this criterion": a diff
// is not visible from inside a test. That half is a review check, named here so
// the reviewer knows it is theirs and does not read this file as covering it.
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const CLIENT_SRC = join(__dirname, "..", "..", "..");

const LIB_DIR = join(CLIENT_SRC, "lib", "construction");

/** Every `.ts`/`.tsx` file under `client/src`, with its path relative to it. */
function sourceFiles(dir: string, prefix = ""): { path: string; text: string }[] {
  const out: { path: string; text: string }[] = [];
  for (const entry of readdirSync(dir)) {
    if (entry === "node_modules") continue;
    const full = join(dir, entry);
    const rel = prefix === "" ? entry : `${prefix}/${entry}`;
    if (statSync(full).isDirectory()) {
      out.push(...sourceFiles(full, rel));
      continue;
    }
    if (!/\.tsx?$/.test(entry)) continue;
    out.push({ path: rel, text: readFileSync(full, "utf8") });
  }
  return out;
}

describe("the construction library has no rendered surface (UX-1)", () => {
  it("is imported by nothing under client/src", () => {
    const importers = sourceFiles(CLIENT_SRC)
      .filter(({ path }) => !path.startsWith("lib/construction/"))
      .filter(({ text }) => text.includes("lib/construction"))
      .map(({ path }) => path);
    // The whole list, so a failure names the file that wired it in rather than
    // reporting a count — the next reader needs to know whether it is -2896's
    // work landing early or an accident.
    expect(importers).toEqual([]);
  });

  // BREAK: the row above also passes if `lib/construction` is reached through a
  // path spelling it does not contain — a relative import from a sibling
  // directory, or the `@/` alias. Both are searched for by their own spelling.
  it("is not reached through a relative or aliased import either", () => {
    const reaching = sourceFiles(CLIENT_SRC)
      .filter(({ path }) => !path.startsWith("lib/construction/"))
      .filter(({ text }) => /from\s+["'][^"']*construction(\/|["'])/.test(text))
      .map(({ path }) => path);
    expect(reaching).toEqual([]);
  });

  it("still carries the kept-for marker naming lg-construction-view-2896", () => {
    const index = readFileSync(join(LIB_DIR, "index.ts"), "utf8");
    expect(index.split("\n")[0]).toContain("kept-for: lg-construction-view-2896");
  });

  // BREAK: a scan that found no files would pass both rows above and prove
  // nothing. The traversal is asserted to have reached real source, including
  // the two directories UX-1 names, so a wrong `CLIENT_SRC` is a red row.
  it("really scanned client/src, pages and components included", () => {
    const files = sourceFiles(CLIENT_SRC).map(({ path }) => path);
    expect(files.length).toBeGreaterThan(100);
    expect(files.some((path) => path.startsWith("pages/"))).toBe(true);
    expect(files.some((path) => path.startsWith("components/"))).toBe(true);
    expect(files).toContain("lib/construction/index.ts");
  });
});
