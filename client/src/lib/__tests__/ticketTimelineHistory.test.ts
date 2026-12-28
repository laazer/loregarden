import type { LedgerAttempt, LedgerVisit } from "../../api/types";
import type { HistoryLine } from "../../utils/ticketHistory";
import { buildTicketTimeline } from "../ticketTimeline";
import { GATE_GRACE_MS, visitForLine, weaveHistory } from "../ticketTimelineHistory";

function visit(stage_key: string, started: string, finished: string, visit_number = 1): LedgerVisit {
  const attempt: LedgerAttempt = {
    run_id: `${stage_key}-${visit_number}`,
    run_code: "run",
    agent_id: "agent",
    skill_name: "",
    status: "succeeded",
    started_at: started,
    finished_at: finished,
    duration_seconds: 60,
    error_tail: "",
  };
  return { stage_key, visit_number, status: "succeeded", is_parallel: false, attempts: [attempt] };
}

function line(id: string, at: string, overrides: Partial<HistoryLine> = {}): HistoryLine {
  return { id, at, type: "GateEvaluated", text: id, tone: "normal", ...overrides };
}

// The shape of lg-carry-product-896: spec, then test-design, then a second spec pass.
const VISITS = buildTicketTimeline(
  [
    visit("spec", "2026-12-16T17:53:06Z", "2026-12-16T18:01:17Z"),
    visit("test-design", "2026-12-16T18:01:57Z", "2026-12-16T18:38:52Z"),
    visit("spec", "2026-12-16T19:23:55Z", "2026-12-16T19:32:39Z", 2),
  ],
  [],
).visits;

describe("visitForLine", () => {
  it("files a gate that lands after its stage ended, inside the grace, under that visit", () => {
    // spec ended 18:01:17; its gate passed at 18:01:57, the same second test-design began.
    expect(visitForLine(VISITS, line("g", "2026-12-16T18:01:57Z", { stageKey: "spec" }))).toBe(0);
  });

  it("files a decision made while its stage ran under that visit", () => {
    const repair = line("r", "2026-12-16T18:33:41Z", { type: "OrchestratorDecision", stageKey: "test-design" });
    expect(visitForLine(VISITS, repair)).toBe(1);
  });

  it("takes the latest pass of the stage begun by then, not the first", () => {
    expect(visitForLine(VISITS, line("g2", "2026-12-16T19:33:25Z", { stageKey: "spec" }))).toBe(2);
  });

  it("leaves a line about a stage between visits once another stage has overtaken it past the grace", () => {
    // A requeue of spec while test-design runs is about spec's NEXT pass.
    const at = new Date(Date.parse("2026-12-16T18:01:17Z") + GATE_GRACE_MS + 1000).toISOString();
    expect(visitForLine(VISITS, line("q", at, { type: "OrchestratorDecision", stageKey: "spec" }))).toBe(-1);
  });

  it("leaves a line with no stage, or a stage with no visit yet, between visits", () => {
    expect(visitForLine(VISITS, line("s", "2026-12-16T18:10:00Z", { type: "TicketStateChanged" }))).toBe(-1);
    expect(visitForLine(VISITS, line("i", "2026-12-16T18:10:00Z", { stageKey: "implement" }))).toBe(-1);
  });
});

describe("weaveHistory", () => {
  it("lists visits newest first with their own lines, and puts the rest where they fell", () => {
    const entries = weaveHistory(VISITS, [
      line("before", "2026-12-16T17:00:00Z", { type: "TicketStateChanged" }),
      line("spec-gate", "2026-12-16T18:01:57Z", { stageKey: "spec" }),
      line("moved", "2026-12-16T19:00:00Z", { type: "TicketStateChanged" }),
      line("requeue", "2026-12-16T19:10:00Z", { type: "OrchestratorDecision", stageKey: "spec" }),
      line("td-gate", "2026-12-16T18:39:34Z", { stageKey: "test-design" }),
    ]);
    expect(
      entries.map((entry) =>
        entry.kind === "visit"
          ? `${entry.visit.key}[${entry.lines.map((l) => l.id).join(",")}]`
          : `between[${entry.lines.map((l) => l.id).join(",")}]`,
      ),
    ).toEqual([
      "spec#2[]",
      // Newest first inside a between row, as the visits around it read.
      "between[requeue,moved]",
      "test-design#1[td-gate]",
      "spec#1[spec-gate]",
      "between[before]",
    ]);
  });

  it("does not say a stage's start or end twice: the visit already does", () => {
    const entries = weaveHistory(VISITS, [
      line("started", "2026-12-16T17:53:06Z", { type: "StageStarted", stageKey: "spec" }),
      line("completed", "2026-12-16T18:01:17Z", { type: "StageCompleted", stageKey: "spec" }),
    ]);
    expect(entries.flatMap((entry) => entry.lines)).toEqual([]);
  });

  it("keeps every line of a ticket with no visits, as one between row", () => {
    const lines = [line("a", "2026-12-16T17:00:00Z"), line("b", "2026-12-16T17:05:00Z", { type: "StageStarted", stageKey: "x" })];
    expect(weaveHistory([], lines)).toEqual([{ kind: "between", key: "between-a", lines: [lines[1], lines[0]] }]);
  });

  it("loses no line: every one is placed exactly once", () => {
    const lines = Array.from({ length: 40 }, (_, i) =>
      line(`l${i}`, new Date(Date.parse("2026-12-16T17:00:00Z") + i * 4 * 60_000).toISOString(), {
        stageKey: ["spec", "test-design", undefined, "implement"][i % 4],
        type: i % 4 === 2 ? "TicketStateChanged" : "OrchestratorDecision",
      }),
    );
    const placed = weaveHistory(VISITS, lines).flatMap((entry) => entry.lines.map((l) => l.id));
    expect(placed.sort()).toEqual(lines.map((l) => l.id).sort());
  });
});
