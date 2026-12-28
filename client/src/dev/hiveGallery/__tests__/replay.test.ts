/**
 * Behavioral & break-pass tests for the Hive scene gallery's pure modules:
 * - R-B: `absoluteLogTimes` export (R7 midnight rolling)
 * - R-D: `GALLERY_CASES` table + generated poll-by-poll final-frame assertions
 * - R-E: `checkCase`, `pollCount`, `frameAt` reference stability & boundaries
 */

import fs from "node:fs";
import path from "node:path";

import { POLL_MS } from "../../../components/dashboard/hive/hiveMapText";
import { ACT_DWELL_MS, absoluteLogTimes, buildToolActs, type ToolActsModel } from "../../../lib/hive/toolActs";
import { FAILED_CALL, HIVE_RUN_FIXTURES, MIDNIGHT, NO_CALLS, asActRun } from "../../../test/hiveRunFixtures";
import { GALLERY_CASES, type GalleryCase } from "../cases";
import { checkCase, frameAt, pollCount } from "../replay";

const EXPECTED_CASE_IDS = [
  "burst",
  "failure-dwell",
  "failures-skipped",
  "waiting",
  "ended-mid-act",
  "no-call-lines",
  "midnight",
] as const;

type CaseId = (typeof EXPECTED_CASE_IDS)[number];

/**
 * Drives `frameAt` poll 0..n-1 into `buildToolActs`, carrying `shown.id` as `prevShownId`
 * exactly as `HiveRunsMap` does on the live map.
 */
function replayCase(c: GalleryCase): { polls: ToolActsModel[]; final: ToolActsModel } {
  const fixture = HIVE_RUN_FIXTURES[c.fixture];
  const n = pollCount(c, fixture);
  const stepMs = c.pollMs ?? POLL_MS;
  const polls: ToolActsModel[] = [];
  let prevShownId: string | null = null;
  for (let i = 0; i < n; i += 1) {
    const frame = frameAt(c, fixture, i * stepMs);
    const run = asActRun(fixture, { status: frame.status, lines: frame.lines });
    const model = buildToolActs(run, 0, prevShownId);
    polls.push(model);
    if (model.shown !== null) prevShownId = model.shown.id;
  }
  return { polls, final: polls[polls.length - 1] };
}

describe("R-B: absoluteLogTimes", () => {
  it("rolls a midnight crossing forward by 15 000 ms (B2)", () => {
    const times = absoluteLogTimes("2026-11-24T23:49:53Z", ["23:59:45", "00:00:00"]);
    expect(times).toHaveLength(2);
    expect(times[1] - times[0]).toBe(15_000);
  });

  it("handles null startedAt and multiple midnight crossings without going backwards (break: null/boundary)", () => {
    const times = absoluteLogTimes(null, ["23:59:50", "00:00:05", "23:59:59", "00:00:01"]);
    expect(times[1] - times[0]).toBe(15_000);
    expect(times[3] - times[2]).toBe(2_000);
    for (let i = 1; i < times.length; i += 1) {
      expect(times[i]).toBeGreaterThanOrEqual(times[i - 1]);
    }
  });

  it("returns an empty array for empty times (break: empty input)", () => {
    expect(absoluteLogTimes("2026-11-24T23:49:53Z", [])).toEqual([]);
  });
});

describe("R-E: replay contract (checkCase, pollCount, frameAt)", () => {
  const byId = (id: CaseId) => {
    const found = GALLERY_CASES.find((c) => c.id === id);
    if (!found) throw new Error(`Missing gallery case ${id}`);
    return found;
  };

  it("steps failure-dwell poll by poll at 0 / 2000 / 4000 / 999999 ms (E1)", () => {
    const c = byId("failure-dwell");
    const samples = [
      { t: 0, lines: 1, pollIndex: 0, final: false },
      { t: 2000, lines: 3, pollIndex: 1, final: false },
      { t: 4000, lines: 5, pollIndex: 2, final: true },
      { t: 999_999, lines: 5, pollIndex: 2, final: true },
    ];
    for (const s of samples) {
      const f = frameAt(c, FAILED_CALL, s.t);
      expect(f.lines).toHaveLength(s.lines);
      expect(f.pollIndex).toBe(s.pollIndex);
      expect(f.pollCount).toBe(3);
      expect(f.final).toBe(s.final);
      expect(f.status).toBe("running");
    }
  });

  it("returns the exact same lines reference for two calls in the same poll (E2)", () => {
    const c = byId("failure-dwell");
    const a = frameAt(c, FAILED_CALL, 0);
    const b = frameAt(c, FAILED_CALL, POLL_MS - 1);
    expect(a.lines).toBe(b.lines);

    const heldA = frameAt(c, FAILED_CALL, 4000);
    const heldB = frameAt(c, FAILED_CALL, 60_000);
    expect(heldA.lines).toBe(heldB.lines);
  });

  it("clamps negative sceneElapsedMs to poll 0 (break: negative elapsed)", () => {
    const c = byId("failure-dwell");
    const neg = frameAt(c, FAILED_CALL, -500);
    const zero = frameAt(c, FAILED_CALL, 0);
    expect(neg.pollIndex).toBe(0);
    expect(neg.lines).toBe(zero.lines);
  });

  it("feeds status 'running' on non-final polls and finalStatus only on the final poll (break: premature finalStatus)", () => {
    const c = byId("ended-mid-act");
    expect(frameAt(c, FAILED_CALL, 0).status).toBe("running");
    expect(frameAt(c, FAILED_CALL, 2000).status).toBe("running");
    expect(frameAt(c, FAILED_CALL, 4000).status).toBe("cancelled");
  });

  it("falls back to fixture.status on the final poll when finalStatus is omitted (break: default status)", () => {
    const c = byId("no-call-lines");
    const last = frameAt(c, NO_CALLS, 999_999);
    expect(last.final).toBe(true);
    expect(last.status).toBe(NO_CALLS.status);
  });

  it("returns the D11 error message when toLine is at or beyond fixture length (E3)", () => {
    const n = FAILED_CALL.lines.length;
    const bad: GalleryCase = {
      id: "oob",
      rule: "R2",
      title: "Out of bounds",
      fixture: "FAILED_CALL",
      fromLine: 10,
      toLine: n,
      expect: "never",
    };
    const msg = checkCase(bad, FAILED_CALL);
    expect(msg).toContain("Case oob can't replay:");
    expect(msg).toContain(`lines 10–${n}`);
    expect(msg).toContain("failed-call.json");
    expect(msg).toContain(`(${n} lines)`);
    expect(msg).toContain("Fix its row in cases.ts.");
  });

  it("rejects negative fromLine, inverted range, and missing fixture (break: invalid bounds)", () => {
    const neg: GalleryCase = { ...byId("failure-dwell"), id: "neg", fromLine: -1 };
    const inv: GalleryCase = { ...byId("failure-dwell"), id: "inv", fromLine: 14, toLine: 10 };
    expect(checkCase(neg, FAILED_CALL)).toContain("Case neg can't replay:");
    expect(checkCase(inv, FAILED_CALL)).toContain("Case inv can't replay:");
    expect(checkCase(byId("failure-dwell"), undefined)).toContain("can't replay:");
  });

  it("does not reimplement midnight rolling under src/dev/hiveGallery (R-B no second date-roller)", () => {
    const replaySrc = fs.readFileSync(path.resolve(__dirname, "../replay.ts"), "utf8");
    expect(replaySrc).not.toMatch(/\bDAY_MS\b|86_?400_?000/);
  });
});

describe("R-C: midnight fixture shape", () => {
  it("has 360 lines with 23:59:45 -> 00:00:00 between lines 99 and 100 and git commit at line 84 (C1)", () => {
    expect(MIDNIGHT.lines).toHaveLength(360);
    expect(MIDNIGHT.lines[99].time).toBe("23:59:45");
    expect(MIDNIGHT.lines[100].time).toBe("00:00:00");
    expect(MIDNIGHT.lines[84].text).toMatch(/^call · Bash · git commit/);
  });
});

describe("R-D: generated final-frame assertions over GALLERY_CASES (D1)", () => {
  const EXPECTATIONS: Record<CaseId, (res: { polls: ToolActsModel[]; final: ToolActsModel }) => void> = {
    burst: ({ polls, final }) => {
      expect(polls).toHaveLength(2);
      expect(final.acts).toHaveLength(28);
      expect(final.shown).not.toBeNull();
      expect(final.shown?.place).toBe("shell");
      expect(final.shown?.label).toBe("python3");
      expect(final.shown?.state).toBe("running");
      expect(final.shown?.callsInLog).toBe(2);
      expect(final.lagMs).toBe(0);
      expect(final.failuresSkipped).toBe(0);
      expect(final.phase).toBe("active");
      expect(final.activity).toBe("calls");
    },
    "failure-dwell": ({ polls, final }) => {
      expect(polls).toHaveLength(3);
      // Poll-by-poll check kills a mutation that skips intermediate prevShownId updates.
      expect(polls[0].shown?.place).toBe("files");
      expect(polls[0].shown?.state).toBe("running");
      expect(polls[0].lagMs).toBe(0);
      expect(polls[1].shown?.id).toBe(polls[0].shown?.id);
      expect(polls[1].shown?.callsInLog).toBe(2);
      expect(polls[1].lagMs).toBe(0);

      expect(final.acts).toHaveLength(3);
      expect(final.shown?.place).toBe("files");
      expect(final.shown?.label).toContain("sed");
      expect(final.shown?.state).toBe("failed");
      expect(final.lagMs).toBe(ACT_DWELL_MS);
      expect(final.failuresSkipped).toBe(0);
      expect(final.phase).toBe("active");
    },
    "failures-skipped": ({ polls, final }) => {
      expect(polls).toHaveLength(2);
      expect(final.acts).toHaveLength(9);
      expect(final.shown?.place).toBe("control");
      expect(final.shown?.label).toContain("create ticket");
      expect(final.shown?.state).toBe("failed");
      expect(final.lagMs).toBe(0);
      expect(final.failuresSkipped).toBe(1);
    },
    waiting: ({ polls, final }) => {
      expect(polls).toHaveLength(3);
      expect(final.acts).toHaveLength(3);
      expect(final.acts[final.acts.length - 1].place).toBe("shell");
      expect(final.acts[final.acts.length - 1].label).toContain("echo");
      expect(final.acts[final.acts.length - 1].state).toBe("running");
      expect(final.phase).toBe("waiting");
      expect(final.lagMs).toBe(0);
      expect(final.failuresSkipped).toBe(0);
    },
    "ended-mid-act": ({ polls, final }) => {
      expect(polls).toHaveLength(3);
      expect(final.acts).toHaveLength(3);
      expect(final.acts.map((a) => a.state)).toEqual(["done", "failed", "unknown"]);
      expect(final.shown?.state).toBe("unknown");
      expect(final.shown?.label).toContain("sed");
      expect(final.lagMs).toBe(0);
      expect(final.failuresSkipped).toBe(0);
      expect(final.phase).toBe("ended");
    },
    "no-call-lines": ({ polls, final }) => {
      expect(polls).toHaveLength(2);
      expect(final.acts).toHaveLength(0);
      expect(final.shown).toBeNull();
      expect(final.activity).toBe("unknown");
      expect(final.lagMs).toBe(0);
      expect(final.failuresSkipped).toBe(0);
    },
    midnight: ({ polls, final }) => {
      expect(polls).toHaveLength(38);
      expect(final.acts).toHaveLength(2);
      expect(final.acts[0].place).toBe("shell");
      expect(final.acts[0].callsInLog).toBe(1);
      expect(final.acts[0].time).toBe("23:58:47");
      expect(final.acts[1].place).toBe("files");
      // Lines 87-100 are seven consecutive files calls (cat ×3, grep ×2, sed ×2), so R1 folds them
      // into one act, and the classifier labels a call by its description, not its `sed:` prefix.
      // Spec 123ee12e's "×2" and "sed: …" were written before midnight.json was recorded.
      expect(final.acts[1].callsInLog).toBe(7);
      expect(final.acts[1].time).toBe("00:00:00");
      expect(final.acts[1].label).toBe("Read file_store head");
      expect(final.acts[1].firstAtMs).toBeGreaterThan(final.acts[0].firstAtMs);
      expect(final.shown?.id).toBe(final.acts[1].id);
    },
  };

  it("declares the 7 spec cases in order, each with a valid window and non-empty expect sentence (D7)", () => {
    expect(GALLERY_CASES.map((c) => c.id)).toEqual([...EXPECTED_CASE_IDS]);
    for (const c of GALLERY_CASES) {
      expect(checkCase(c, HIVE_RUN_FIXTURES[c.fixture])).toBeNull();
      expect(c.expect.trim().length).toBeGreaterThan(0);
    }
  });

  it.each(GALLERY_CASES.map((c) => [c.id, c] as const))(
    "replays case %s poll by poll to its measured final frame",
    (id, c) => {
      const check = EXPECTATIONS[id as CaseId];
      if (!check) {
        throw new Error(`No final-frame expectation registered for gallery case "${id}"`);
      }
      check(replayCase(c));
    },
  );
});
