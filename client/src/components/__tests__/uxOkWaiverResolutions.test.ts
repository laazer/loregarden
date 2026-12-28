/**
 * lg-carry-product-3298 criteria 1 and 11 — the two findings that take a
 * verified `ux-ok:` waiver instead of copy, and the one that takes copy
 * instead of a waiver.
 *
 * ## Why this is a test and not the gate run
 *
 * `node .lefthook/scripts/ts_ux_states_check.cjs --all …` (criterion 2) exits 0
 * for THREE different resolutions, only one of which criterion 1 allows:
 *
 * 1. the waiver criterion 1 asks for;
 * 2. a `//`-prefixed `ux-ok:` line above the span — `gate_waivers.cjs`'s
 *    `commentLines` counts a `//` line as comment wherever it is, so the gate
 *    accepts it, while in JSX it is not a comment at all and renders as text;
 * 3. any `EMPTY_STATE_PATTERNS` text or length guard threaded into the file,
 *    which clears the WHOLE file in `missingEmptyStateErrors` whatever it says.
 *
 * And the branch-scoped form passes with a BROKEN waiver, because a comment
 * inserted above a span leaves the span's own lines untouched and `spanTouched`
 * is then false. So the gate cannot close criterion 1; these assertions do.
 *
 * ## Stated limits
 *
 * The reason assertions are shape, not truth: they check that each reason names
 * the parent decision criterion 11 requires it to name. Whether the claim is
 * TRUE at the cited lines is a reviewer's job — criterion 11 says a false
 * `ux-ok:` reads as a High finding — and is pinned at source by
 * `logFeedState.ts` and `ignoreReason.ts`'s own tests, not here.
 */

import { execFileSync, spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";

// The gate's own waiver module, not a copy of it: the question "would the gate
// read this waiver as applying?" has exactly one right answer and it lives here.
const GATE_WAIVERS = join(__dirname, "..", "..", "..", "..", ".lefthook", "scripts", "gate_waivers.cjs");
// eslint-disable-next-line @typescript-eslint/no-require-imports
const { waiversFor, commentLines } = require(GATE_WAIVERS) as {
  waiversFor: (
    marker: string,
    lines: string[],
  ) => { waived: (start: number, end: number) => boolean; shortWaiverLine: (start: number, end: number) => number | null };
  commentLines: (lines: string[]) => Set<number>;
};

const REPO = join(__dirname, "..", "..", "..", "..");
const MARKER = "ux-ok:";

/**
 * The revision these diffs are graded against. A local checkout carries `main`;
 * a CI checkout of a pull-request head carries only `origin/main`, and a stale
 * local `main` grades the diff against the wrong tree. So resolve the first ref
 * that exists, newest-first, and fail loudly naming what was tried rather than
 * letting `git diff main` die with `bad revision`.
 */
function baseRev(): string {
  const tried = ["origin/main", "main"];
  for (const ref of tried) {
    const probe = spawnSync("git", ["rev-parse", "--verify", "--quiet", `${ref}^{commit}`], {
      cwd: REPO,
      encoding: "utf8",
    });
    if (probe.status === 0 && probe.stdout.trim() !== "") return probe.stdout.trim();
  }
  throw new Error(`no base revision to diff against: none of ${tried.join(", ")} resolves in ${REPO}`);
}

/** `git diff --unified=0 <base> -- <path>`, against whichever base ref exists. */
function diffAgainstBase(relPath: string): string {
  return execFileSync("git", ["diff", "--unified=0", baseRev(), "--", relPath], {
    cwd: REPO,
    encoding: "utf8",
  });
}

/** The two files criterion 1 resolves with a waiver, and what criterion 11 says each reason must name. */
const WAIVED = [
  {
    path: "client/src/components/logs/LaneLogView.tsx",
    /** The `.map()` the audit filed at :69. */
    span: /\blines\.map\(/,
    /**
     * Criterion 11: the reason must name logFeedState's two already-decided
     * empty branches, because duplicating a length check here would be a
     * second answer to a question that module answers for both log panes.
     */
    mustName: [/logFeedState|logFeedState\.ts/i, /empty-detached/i, /\bempty\b/i],
  },
  {
    path: "client/src/components/IgnoreApprovalModal.tsx",
    /** The `.map()` the audit filed at :98. */
    span: /\bignorePresets\([^)]*\)\.map\(/,
    /**
     * Criterion 11: the reason must say the array can never be empty —
     * `ignorePresets` pushes three presets unconditionally — so that no copy is
     * invented for an unreachable state.
     */
    mustName: [/ignorePresets|ignoreReason/i, /never empty|cannot be empty|always|at least (three|3)|>=\s*3|≥\s*3/i],
  },
];

const PANE = "client/src/components/dashboard/DashboardWorkspacesPane.tsx";

function sourceOf(relPath: string): string[] {
  return readFileSync(join(REPO, relPath), "utf8").split("\n");
}

/** 1-based line of the single `.map()` span the audit filed against this file. */
function spanLine(lines: string[], span: RegExp): number {
  const hits = lines.flatMap((line, i) => (span.test(line) ? [i + 1] : []));
  expect(hits).toHaveLength(1);
  return hits[0];
}

/** The `ux-ok:` reason text on one line, read the way `gate_waivers.cjs` reads it. */
function reasonOn(line: string): string | null {
  const at = line.indexOf(MARKER);
  if (at === -1) return null;
  return line
    .slice(at + MARKER.length)
    .replace(/(?:\*\/|\}|\s)*$/, "")
    .trim();
}

describe.each(WAIVED)("$path — the ux-ok: waiver criterion 1 asks for", ({ path, span, mustName }) => {
  it("the gate reads a substantive waiver as covering the .map() span", () => {
    const lines = sourceOf(path);
    const at = spanLine(lines, span);
    const { waived, shortWaiverLine } = waiversFor(MARKER, lines);

    // `waived` walks up the contiguous comment block above the span and
    // requires a reason of at least MIN_WAIVER_REASON_CHARS (12).
    expect(waived(at, at)).toBe(true);
    expect(shortWaiverLine(at, at)).toBeNull();
  });

  // Kills: `// ux-ok: …` above the span. The gate accepts it — `commentLines`
  // counts any `//` line as comment — but JSX has no line comments, so it
  // renders to the operator as text. Criterion 1 requires a `{/* … */}` block.
  it("the waiver is a JSX block comment, not a // line the operator would read", () => {
    const lines = sourceOf(path);
    const markerLines = lines.flatMap((line, i) => (line.includes(MARKER) ? [i + 1] : []));
    expect(markerLines.length).toBeGreaterThan(0);

    for (const n of markerLines) {
      // Walk up to the first line of this comment block and check how it opened.
      const comments = commentLines(lines);
      let first = n;
      while (first > 1 && comments.has(first - 1)) first -= 1;
      expect(lines[first - 1].trim().startsWith("{/*")).toBe(true);
      expect(lines[n - 1].trim().startsWith("//")).toBe(false);
    }
  });

  it("the reason names the parent decision criterion 11 requires it to name", () => {
    const lines = sourceOf(path);
    const reason = lines.map(reasonOn).find((r) => r !== null && r.length > 0)!;
    expect(typeof reason).toBe("string");
    for (const pattern of mustName) {
      expect(reason).toMatch(pattern);
    }
  });

  // Kills: resolution 3 — threading EMPTY_STATE_PATTERNS text or a
  // `workspaces.length === 0`-shaped guard into a waived file to silence the
  // scanner, and any invented copy for a state criterion 11 says is already
  // decided (LaneLogView) or unreachable (IgnoreApprovalModal). A comment adds
  // no element, so an honest waiver's whole diff is added comment lines.
  it("nothing but comment lines was added, and nothing was removed", () => {
    const diff = diffAgainstBase(path);
    const body = diff.split("\n").filter((l) => !/^(diff |index |--- |\+\+\+ |@@)/.test(l));

    const removed = body.filter((l) => l.startsWith("-"));
    expect(removed).toEqual([]);

    const added = body.filter((l) => l.startsWith("+")).map((l) => l.slice(1));
    const addedAreComments = commentLines(added);
    added.forEach((line, i) => {
      if (line.trim() === "") return;
      expect({ line, isComment: addedAreComments.has(i + 1) }).toEqual({ line, isComment: true });
    });
  });
});

describe(`${PANE} — the finding criterion 1 resolves with copy, not a waiver`, () => {
  // Kills: waiving all three. Criterion 1 gives this file the real empty state
  // plus the loading and error states; a `ux-ok:` here would exit the gate 0
  // with the blank pane this ticket exists to remove still in place.
  it("carries no ux-ok: marker", () => {
    expect(sourceOf(PANE).filter((l) => l.includes(MARKER))).toEqual([]);
  });

  // Kills: satisfying the theme/type gates' spirit by hand. Criterion 6: the
  // class is `.empty-tree`, with no new CSS, no inline style, no hex/rgba and
  // no font-size on the newly added lines. The pane's pre-existing inline rgba
  // on the workspace icon is explicitly out of scope, so this grades added
  // lines only — the same scope the gates use.
  it("adds no colour literal and no font-size on its new lines", () => {
    const diff = diffAgainstBase(PANE);
    const added = diff
      .split("\n")
      .filter((l) => l.startsWith("+") && !l.startsWith("+++"))
      .map((l) => l.slice(1));

    for (const line of added) {
      expect(line).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
      expect(line).not.toMatch(/\brgba?\(/);
      expect(line).not.toMatch(/font-size|fontSize/);
    }
  });
});

// The diffs above are only evidence if they ran. `git diff main` died with
// `bad revision` on a CI checkout of a pull-request head, where no local `main`
// exists — three assertions reported as failures that had graded nothing.
describe("the base revision these diffs are graded against", () => {
  it("resolves to a commit without depending on a local main branch", () => {
    expect(baseRev()).toMatch(/^[0-9a-f]{40}$/);
  });

  it("passes no literal branch name to git", () => {
    const source = readFileSync(join(__dirname, "uxOkWaiverResolutions.test.ts"), "utf8");
    expect(source).not.toMatch(/"diff",\s*"--unified=0",\s*"(main|origin\/main)"/);
  });
});
