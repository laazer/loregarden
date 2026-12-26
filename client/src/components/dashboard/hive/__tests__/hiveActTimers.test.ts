/**
 * The timer census (AC6) and the single source of the pulse's 900 ms (AC7) —
 * lg-hive-office-2872, spec R6-AC4 and R6-AC5.
 *
 * AC6 is written as an ENUMERATION on purpose: "the reported timer is gone" is a check on one
 * line, and the class is "a Hive component measuring choreography with its own timer". So this
 * walks both directories, finds every timer, and holds each one to the scheduler shape — the
 * callback bumps a tick and carries no pulse identity, duration or list. The easiest place to
 * smuggle the old behaviour back is a `setTimeout` whose callback calls
 * `setPulses(filter(...))`: that is still a measurement wearing a scheduler's clothes.
 *
 * The tree is read once, in module scope, and files that cannot match are skipped before any
 * of this does any work.
 */

import fs from "node:fs";
import path from "node:path";

const HIVE_COMPONENTS = path.resolve(__dirname, "..");
const HIVE_LIB = path.resolve(__dirname, "..", "..", "..", "..", "lib", "hive");

/** The timer APIs a component could measure with. */
const TIMER_CALL = /\b(?:window\.)?(setTimeout|setInterval|requestAnimationFrame|requestIdleCallback)\s*\(/g;

/**
 * Every timer the two directories may still hold, and why. A new entry here is a decision, not
 * a fix: the spec's census (artifact 4039d31d-56cd-474f-af5b-26078d01b52c) lists exactly these.
 */
const PERMITTED = new Set([
  // Schedules a re-render on the stage-driven CSS floor; the clock still decides what is drawn.
  "HiveCssFloor.tsx",
  // The beat-boundary re-render scheduler this ticket introduces. Its callback bumps a tick.
  "HiveRunsMap.tsx",
  // A 1200 ms copied-toast timer. UI feedback, not choreography; out of scope on the ticket.
  "HiveDebugOverlay.tsx",
  // useFloorMotion.ts drives ONE per-frame requestAnimationFrame loop for the whole floor and
  // writes each body's position to the DOM. It measures nothing — it is a render driver, which
  // D9 puts out of scope. `lg-hive-workplace-900` moved it here from the per-body loop in
  // HiveCssAgent.tsx, which now schedules no frames at all. The spec's census (R6-AC4) greps
  // `setTimeout` only and so never saw either; recorded as a decision, not a narrowed grep.
  "useFloorMotion.ts",
]);

/** Files whose timer is a re-render scheduler and must therefore hold nothing of the motion. */
const SCHEDULERS = new Set(["HiveCssFloor.tsx", "HiveRunsMap.tsx"]);

/** Words that mean the callback is deciding motion rather than asking for a re-render. */
const MEASUREMENT = /pulse|Pulse|beats?\b|Beat|flight|Flight|act\b|acts\b|Act\b|\.filter\(|new Set\(|FLIGHT_MS|PULSE_MS/;

interface Site {
  file: string;
  dir: string;
  api: string;
  /** The call's arguments, from the opening paren to its match. */
  args: string;
}

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__tests__") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...sourceFiles(full));
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(full);
  }
  return out;
}

/** The substring from `open` (an index pointing at `(`) to its matching `)`. */
function balanced(text: string, open: number): string {
  let depth = 0;
  for (let i = open; i < text.length; i += 1) {
    if (text[i] === "(") depth += 1;
    else if (text[i] === ")") {
      depth -= 1;
      if (depth === 0) return text.slice(open + 1, i);
    }
  }
  return text.slice(open);
}

const FILES = [
  ...sourceFiles(HIVE_COMPONENTS).map((f) => ({ full: f, dir: "components/dashboard/hive" })),
  ...sourceFiles(HIVE_LIB).map((f) => ({ full: f, dir: "lib/hive" })),
].map(({ full, dir }) => ({ full, dir, name: path.basename(full), text: fs.readFileSync(full, "utf8") }));

const SITES: Site[] = FILES.flatMap(({ name, dir, text }) => {
  // Cheap reject first: most of these files hold no timer at all.
  if (!/setTimeout|setInterval|requestAnimationFrame|requestIdleCallback/.test(text)) return [];
  const found: Site[] = [];
  for (const match of text.matchAll(TIMER_CALL)) {
    const open = match.index! + match[0].length - 1;
    found.push({ file: name, dir, api: match[1], args: balanced(text, open) });
  }
  return found;
});

describe("the timer census over both Hive directories (AC6, R6-AC4)", () => {
  it("read the real tree: the walk found the files the census names", () => {
    // A walk that found nothing would pass every assertion below vacuously.
    const names = FILES.map((f) => f.name);
    expect(names).toContain("HiveRunsMap.tsx");
    expect(names).toContain("HiveCssFloor.tsx");
    expect(names).toContain("toolActs.ts");
    expect(names).toContain("actBeats.ts");
    expect(FILES.length).toBeGreaterThan(20);
  });

  it("holds no timer outside the permitted re-render schedulers and the copied toast", () => {
    const offenders = SITES.filter((s) => !PERMITTED.has(s.file)).map((s) => `${s.dir}/${s.file}: ${s.api}`);
    expect(offenders).toEqual([]);
  });

  it("gives every surviving scheduler's callback no pulse identity, duration or list", () => {
    // Break: `window.setTimeout(() => setPulses((c) => c.filter(...)), PULSE_MS + 100)` passes
    // the file allowlist above and is the exact defect this ticket removes.
    const measuring = SITES.filter((s) => SCHEDULERS.has(s.file) && MEASUREMENT.test(s.args)).map(
      (s) => `${s.file}: ${s.api}(${s.args.slice(0, 120)})`,
    );
    expect(measuring).toEqual([]);
  });

  it("leaves HiveRunsMap.tsx exactly one timer, and it schedules a re-render", () => {
    const mine = SITES.filter((s) => s.file === "HiveRunsMap.tsx");
    expect(mine.map((s) => s.api)).toEqual(["setTimeout"]);
    // The callback's only effect is a tick: a state setter incrementing a counter.
    expect(mine[0].args).toMatch(/set[A-Za-z]*\(\s*\(?\s*\w*\s*\)?\s*=>\s*\w+\s*\+\s*1\s*\)/);
  });

  it("keeps no timer at all in lib/hive, which is where the pure model lives", () => {
    expect(SITES.filter((s) => s.dir === "lib/hive")).toEqual([]);
  });
});

describe("FLIGHT_MS is the single source of the pulse's 900 ms (AC7, R6-AC5)", () => {
  const css = fs.readFileSync(path.join(HIVE_COMPONENTS, "HiveAgentMap.css"), "utf8");
  const runsMap = fs.readFileSync(path.join(HIVE_COMPONENTS, "HiveRunsMap.tsx"), "utf8");
  const picture = fs.readFileSync(path.join(HIVE_COMPONENTS, "HiveMapPicture.tsx"), "utf8");

  it("drives the hive-map-pulse animation from a custom property, not a second 0.9s literal", () => {
    const rule = /\.hive-map__pulse\s*\{[^}]*\}/.exec(css);
    expect(rule).not.toBeNull();
    expect(rule![0]).toMatch(/animation:[^;]*hive-map-pulse[^;]*var\(--[a-z-]*pulse[a-z-]*\)/);
    // Break: leaving `0.9s` beside the custom property, so the constant and the keyframe can drift.
    expect(rule![0]).not.toMatch(/\b0?\.9s\b|\b900ms\b/);
  });

  it("sets that custom property from the constant, in the component that owns the picture", () => {
    const owner = `${runsMap}\n${picture}`;
    expect(owner).toMatch(/FLIGHT_MS/);
    expect(owner).toMatch(/--[a-z-]*pulse[a-z-]*["']?\s*[:,]/);
  });

  it("adds no per-file reduced-motion rule: the app-wide one already covers the keyframe (D5)", () => {
    // An accepted limit, not a defect. The beats decide presence and index.css suppresses the
    // animation, so a second rule here would be a second policy to keep in step.
    expect(css).not.toMatch(/prefers-reduced-motion/);
    const root = fs.readFileSync(path.resolve(HIVE_COMPONENTS, "..", "..", "..", "index.css"), "utf8");
    expect(root).toMatch(/@media \(prefers-reduced-motion: reduce\)/);
  });

  it("no longer declares PULSE_MS anywhere in the Hive components", () => {
    const declaring = FILES.filter((f) => /\bPULSE_MS\b/.test(f.text)).map((f) => f.name);
    expect(declaring).toEqual([]);
  });
});
