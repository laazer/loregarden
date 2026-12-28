/**
 * One body per live run, and three readings that are never the same thing.
 *
 * `lg-hive-workplace-900`, requirements **R4** (the adapter), **R21-e** and
 * **R22** (the staleness window). `hiveBodiesFromRuns` is the whole seam
 * between the queue feed and the Floor: it is pure, it takes `now` as a
 * parameter, and it never sorts, filters or groups — the feed promises the
 * order (R1) and a second opinion here would reshuffle the office.
 *
 * Written before the module exists.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";

import type { ActiveRun } from "../../queueSocket";
import {
  FLOOR_STALE_AFTER_MS,
  hiveBodiesFromRuns,
  type HiveRunBody,
} from "../runBodies";

const NOW = Date.parse("2026-11-27T12:00:00Z");

function at(msAgo: number): string {
  return new Date(NOW - msAgo).toISOString();
}

function run(overrides: Partial<ActiveRun> = {}): ActiveRun {
  return {
    run_id: "run-1",
    ticket_id: "ticket-1",
    ticket_title: "Hive: a workspace-level view",
    workspace_name: "loregarden",
    workspace_slug: "loregarden",
    agent_name: "backend_implementer",
    stage_key: "implement",
    slot_number: 1,
    elapsed_seconds: 252,
    status: "running",
    agent_id: "backend_implementer",
    assigned_at: at(252_000),
    last_seen_at: at(30_000),
    ...overrides,
  } as ActiveRun;
}

describe("hiveBodiesFromRuns — one body per run, in the feed's order", () => {
  it("returns one body per run, keyed on run_id, in the input order (R4-a)", () => {
    const runs = Array.from({ length: 12 }, (_, n) =>
      run({ run_id: `run-${11 - n}`, ticket_id: `ticket-${n}` }),
    );

    const bodies = hiveBodiesFromRuns(runs, NOW);

    expect(bodies).toHaveLength(12);
    // Deliberately descending: a body list that happens to be sorted would
    // pass an ascending fixture. The adapter must not sort at all.
    expect(bodies.map((b) => b.id)).toEqual(runs.map((r) => r.run_id));
  });

  it("does not group two runs that share a ticket or an agent (R4-a)", () => {
    // The old world model folded to one entry per agent_id. One run is one
    // body now, so two runs of the same agent are two characters.
    const bodies = hiveBodiesFromRuns(
      [
        run({ run_id: "run-a", agent_id: "spec", agent_name: "spec" }),
        run({ run_id: "run-b", agent_id: "spec", agent_name: "spec" }),
      ],
      NOW,
    );

    expect(bodies.map((b) => b.id)).toEqual(["run-a", "run-b"]);
  });

  it("does not drop a run whose status is terminal (R4-e)", () => {
    // It is on the floor until the feed drops it: filtering here would make a
    // just-finished run vanish a poll before its desk is freed.
    const bodies = hiveBodiesFromRuns(
      [run({ run_id: "run-done", status: "succeeded" })],
      NOW,
    );

    expect(bodies.map((b) => b.id)).toEqual(["run-done"]);
    expect(bodies[0]!.status).toBe("finished");
  });

  it("is pure: the same input and the same `now` give the same output", () => {
    const runs = [run({ run_id: "run-a" }), run({ run_id: "run-b" })];

    expect(hiveBodiesFromRuns(runs, NOW)).toEqual(hiveBodiesFromRuns(runs, NOW));
  });

  it("does not mutate the runs it is given", () => {
    const runs = [run()];
    const before = JSON.parse(JSON.stringify(runs));

    hiveBodiesFromRuns(runs, NOW);

    expect(runs).toEqual(before);
  });

  it("returns an empty list for an empty feed, which is the common case", () => {
    expect(hiveBodiesFromRuns([], NOW)).toEqual([]);
  });
});

describe("hiveBodiesFromRuns — the status map (R4-b)", () => {
  // Every row of the spec's table, plus the two unmapped strings and "".
  const CASES: [string, HiveRunBody["status"]][] = [
    ["running", "running"],
    ["awaiting_permission", "awaiting"],
    ["blocked", "blocked"],
    ["repairing", "blocked"],
    ["failed", "blocked"],
    ["succeeded", "finished"],
    ["queued", "pending"],
    ["cancelled", "wont_do"],
    ["paused", "unknown"],
    ["something_the_server_grew_later", "unknown"],
    ["", "unknown"],
  ];

  it.each(CASES)("card status %p maps to body status %p", (cardStatus, expected) => {
    const [body] = hiveBodiesFromRuns([run({ status: cardStatus })], NOW);
    expect(body!.status).toBe(expected);
  });

  it("covers every status the body type can take", () => {
    // A map that silently grew a seventh body status would otherwise go
    // untested; this is the assertion that the table above is complete.
    const mapped = new Set(CASES.map(([, expected]) => expected));
    expect([...mapped].sort()).toEqual([
      "awaiting",
      "blocked",
      "finished",
      "pending",
      "running",
      "unknown",
      "wont_do",
    ]);
  });

  it("does not map an unknown status to running (the dangerous default)", () => {
    // A `default: "running"` would read a status nobody understands as twelve
    // busy agents, which is the lie the whole error/unknown design prevents.
    const [body] = hiveBodiesFromRuns([run({ status: "ohno" })], NOW);
    expect(body!.status).not.toBe("running");
  });
});

describe("hiveBodiesFromRuns — the agent name (R4-c)", () => {
  it("falls back to agent_id when agent_name is absent", () => {
    const { agent_name: _drop, ...rest } = run({ agent_id: "spec" });
    const [body] = hiveBodiesFromRuns([rest as ActiveRun], NOW);

    expect(body!.agentId).toBe("spec");
  });

  it("prefers agent_name over agent_id when both are present", () => {
    const [body] = hiveBodiesFromRuns(
      [run({ agent_name: "Spec Agent", agent_id: "spec" })],
      NOW,
    );

    expect(body!.agentId).toBe("Spec Agent");
  });

  it("yields null, not an empty string, when both are empty", () => {
    const [body] = hiveBodiesFromRuns(
      [run({ agent_name: "", agent_id: "" })],
      NOW,
    );

    expect(body!.agentId).toBeNull();
  });

  it("treats an absent agent_name as absent, not as a reason to blank the id", () => {
    // Mutation guard: `run.agent_name ?? run.agent_id` and
    // `run.agent_name || run.agent_id` differ exactly on `agent_name: ""`,
    // which the feed does send (`orchestration_card` writes "" with no run).
    const [body] = hiveBodiesFromRuns(
      [run({ agent_name: "", agent_id: "orchestrator" })],
      NOW,
    );

    expect(body!.agentId).toBe("orchestrator");
  });
});

describe("hiveBodiesFromRuns — nothing is coalesced (R4-d, R21)", () => {
  it("carries a null last_seen_at through as null, with liveness unknown", () => {
    const [body] = hiveBodiesFromRuns([run({ last_seen_at: null })], NOW);

    expect(body!.lastSeenAt).toBeNull();
    expect(body!.liveness).toBe("unknown");
    // The three things it must never become:
    expect(body!.lastSeenAt).not.toBe(0);
    expect(body!.lastSeenAt).not.toBe("");
    expect(body!.liveness).not.toBe("live");
  });

  it("carries an empty ticket title, workspace and stage through as null", () => {
    const [body] = hiveBodiesFromRuns(
      [run({ ticket_title: "", workspace_name: "", stage_key: "" })],
      NOW,
    );

    expect(body!.ticketTitle).toBeNull();
    expect(body!.workspaceName).toBeNull();
    expect(body!.stageKey).toBeNull();
  });

  it("keeps an empty ticket_id as the empty string, which R13 refuses to open", () => {
    const [body] = hiveBodiesFromRuns([run({ ticket_id: "" })], NOW);

    expect(body!.ticketId).toBe("");
  });

  it("keeps elapsed_seconds 0 as 0 rather than turning it into unknown", () => {
    // Zero is a real reading (a run claimed this second), and R21 keeps it
    // distinct from unknown in the other direction too.
    const [body] = hiveBodiesFromRuns([run({ elapsed_seconds: 0 })], NOW);

    expect(body!.elapsedSeconds).toBe(0);
  });
});

describe("the staleness window (R22)", () => {
  it("is five minutes", () => {
    expect(FLOOR_STALE_AFTER_MS).toBe(300_000);
  });

  it("states its derivation in the comment beside it (R22-b)", () => {
    // A bare 300000 is the defect this requirement exists to prevent: 2
    // minutes (clalt's) false-positives on a run that just renewed, and 10
    // minutes is the lease, past which the run is dead rather than quiet.
    const source = readFileSync(join(__dirname, "..", "runBodies.ts"), "utf8");
    const lines = source.split("\n");
    const declared = lines.findIndex((line) => line.includes("FLOOR_STALE_AFTER_MS ="));

    expect(declared).toBeGreaterThanOrEqual(0);
    const comment = lines.slice(Math.max(0, declared - 4), declared).join("\n");
    expect(comment).toContain("RENEWAL_INTERVAL_SECONDS");
    expect(comment).toContain("AGENT_RUN_LEASE");
  });

  it("calls a reading inside the window live (R22-a)", () => {
    const [body] = hiveBodiesFromRuns([run({ last_seen_at: at(299_000) })], NOW);
    expect(body!.liveness).toBe("live");
  });

  it("calls a reading outside the window stale (R22-a)", () => {
    const [body] = hiveBodiesFromRuns([run({ last_seen_at: at(301_000) })], NOW);
    expect(body!.liveness).toBe("stale");
  });

  it("calls a null reading unknown, not stale (R22-a)", () => {
    // Off-by-a-branch guard: treating null as "infinitely old" gives "stale",
    // which renders as "no current activity" — a claim about the run that the
    // feed never made.
    const [body] = hiveBodiesFromRuns([run({ last_seen_at: null })], NOW);
    expect(body!.liveness).toBe("unknown");
  });

  it("derives liveness from the `now` it is given, not from the clock", () => {
    const stamp = at(0);
    const live = hiveBodiesFromRuns([run({ last_seen_at: stamp })], NOW);
    const stale = hiveBodiesFromRuns(
      [run({ last_seen_at: stamp })],
      NOW + FLOOR_STALE_AFTER_MS + 1000,
    );

    expect(live[0]!.liveness).toBe("live");
    expect(stale[0]!.liveness).toBe("stale");
  });

  it("calls a stamp in the future live rather than stale", () => {
    // Clock skew between the server and the browser is ordinary; a negative
    // age must not read as "older than five minutes".
    const [body] = hiveBodiesFromRuns([run({ last_seen_at: at(-60_000) })], NOW);
    expect(body!.liveness).toBe("live");
  });

  it("reads the naive-UTC stamp the feed actually sends as UTC, in any timezone", () => {
    // `queue_cards.py` serializes `AgentRun.last_seen_at` through the ORM's
    // naive-UTC datetime, so the wire form carries no `Z` and no offset:
    // `"2026-11-27T09:56:17.469742"`. ECMAScript parses an offset-less
    // date-time as LOCAL time, so west of UTC every stalled run reads live and
    // east of it every live run reads stale. Measured on the running surface
    // at UTC-5: a stamp six minutes old rendered "running" with the working
    // pose, and only went stale past five hours. `lib/referenceLibrary.ts:170`
    // already normalizes the same server form for the same reason.
    const original = process.env.TZ;
    try {
      process.env.TZ = "America/New_York";
      const naive = (msAgo: number) => new Date(NOW - msAgo).toISOString().replace("Z", "");

      expect(hiveBodiesFromRuns([run({ last_seen_at: naive(301_000) })], NOW)[0]!.liveness).toBe(
        "stale",
      );
      expect(hiveBodiesFromRuns([run({ last_seen_at: naive(299_000) })], NOW)[0]!.liveness).toBe(
        "live",
      );
    } finally {
      process.env.TZ = original;
    }
  });

  it("calls an unparseable stamp unknown rather than throwing or guessing", () => {
    const [body] = hiveBodiesFromRuns([run({ last_seen_at: "not a date" })], NOW);
    expect(body!.liveness).toBe("unknown");
  });
});

describe("the module coalesces nothing (R21-e)", () => {
  it("contains no ?? 0, ?? \"\" or ?? \"idle\"", () => {
    const source = readFileSync(join(__dirname, "..", "runBodies.ts"), "utf8");

    expect(source).not.toMatch(/\?\?\s*0\b/);
    expect(source).not.toMatch(/\?\?\s*""/);
    expect(source).not.toMatch(/\?\?\s*"idle"/);
  });

  it("takes `now` as a parameter rather than reading the clock", () => {
    // R4's purity constraint, and what makes every test above deterministic.
    const source = readFileSync(join(__dirname, "..", "runBodies.ts"), "utf8");

    expect(source).not.toContain("Date.now()");
    expect(source).not.toContain("performance.now()");
  });

  it("does not consult the crew map, so one run stays one body", () => {
    const source = readFileSync(join(__dirname, "..", "runBodies.ts"), "utf8");

    expect(source).not.toContain("crewForStation");
  });
});
