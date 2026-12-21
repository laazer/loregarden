import type { CanaryNight } from "../../api/canaryApi";
import { canaryOutcome, canaryRank, canaryTokens, canaryWallTime } from "../canaryStatus";

const night = (fields: Partial<CanaryNight>): CanaryNight => ({
  night: "2026-12-09",
  status: "passed",
  failed_at: "",
  failed_stage: "",
  cause: "",
  ticket_id: null,
  ticket_external_id: "",
  runs: 0,
  total_tokens: null,
  wall_seconds: null,
  started_at: "2026-12-09T07:00:00",
  finished_at: null,
  ...fields,
});

describe("canaryOutcome", () => {
  it.each([
    [{ status: "passed" }, "Passed", "", "ok"],
    [{ status: "running" }, "Running", "", "neutral"],
    [{ status: "missed" }, "Missed", "", "warn"],
    [{ status: "skipped" }, "Skipped", "", "ok"],
    [{ status: "transient", failed_stage: "triage" }, "Not tested", "at triage", "warn"],
    [{ status: "failed", failed_at: "stage", failed_stage: "implement" }, "Failed", "at implement", "bad"],
    [{ status: "failed", failed_at: "timeout", failed_stage: "gate" }, "Timed out", "at gate", "bad"],
    [{ status: "failed", failed_at: "readiness" }, "Failed", "at the readiness check", "bad"],
    [{ status: "failed", failed_at: "setup" }, "Failed", "at setup", "bad"],
    [{ status: "failed", failed_at: "dispatch" }, "Failed", "at dispatch", "bad"],
  ] as const)("%o reads %s %s", (fields, word, where, tone) => {
    expect(canaryOutcome(night(fields))).toEqual({ word, where, tone });
  });
});

it("ranks a failing latest night above a missed, running, passed or absent one", () => {
  const history = (status: CanaryNight["status"]) => ({
    workspace_slug: "w",
    switch: "on" as const,
    utc_hour: 7,
    nights: [night({ status })],
  });
  const ranks = (["failed", "transient", "missed", "running", "passed"] as const).map((s) =>
    canaryRank(history(s)),
  );
  expect(ranks).toEqual([...ranks].sort((a, b) => b - a));
  expect(new Set(ranks).size).toBe(5);
  expect(canaryRank(undefined)).toBeLessThan(Math.min(...ranks));
});

it("says a cost was unmeasured rather than zero", () => {
  expect(canaryTokens(night({ total_tokens: null }))).toBe("unmeasured");
  expect(canaryTokens(night({ total_tokens: 11_636_086 }))).toBe("11.6M");
  expect(canaryTokens(night({ total_tokens: 900 }))).toBe("900");
  expect(canaryWallTime(night({ wall_seconds: null }))).toBe("—");
  expect(canaryWallTime(night({ wall_seconds: 1740 }))).toBe("29 min");
  expect(canaryWallTime(night({ wall_seconds: 32_859 }))).toBe("9 h 8 min");
});
