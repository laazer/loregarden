/**
 * Behavioral & break-pass tests for the `HiveRunsMap` pure view split (R-A):
 * - A3: two `HiveRunsMap` instances in one document produce no duplicate `id` attributes
 * - `onModels` callback delivers the computed `ToolActsModel[]` in `runs` order
 * - Memo stability: re-rendering with a new `runs` array wrapper holding identical per-run
 *   values does NOT recompute `buildToolActs` and collapse R3 dwell
 */

import { render } from "@testing-library/react";

import { ACT_DWELL_MS, type ToolActsModel } from "../../../../lib/hive/toolActs";
import { FAILED_CALL } from "../../../../test/hiveRunFixtures";
import { HiveClockHarness } from "../../../../test/hiveClockHarness";
import { HiveRunsMap, type HiveRunInput } from "../HiveRunsMap";

function makeRun(lines: HiveRunInput["lines"], overrides: Partial<HiveRunInput> = {}): HiveRunInput {
  return {
    runId: FAILED_CALL.run_id,
    runCode: FAILED_CALL.run_code,
    agentId: FAILED_CALL.agent_id,
    skillName: FAILED_CALL.skill_name,
    stageKey: FAILED_CALL.stage_key,
    status: "running",
    startedAt: FAILED_CALL.started_at,
    adapter: FAILED_CALL.adapter,
    callLinesExpected: FAILED_CALL.call_lines_expected,
    lines,
    logPending: false,
    logFailed: false,
    ...overrides,
  };
}

describe("HiveRunsMap (R-A)", () => {
  it("produces no duplicate id attributes when two instances mount in one document (A3)", () => {
    const run = makeRun(FAILED_CALL.lines.slice(10, 15));
    const { container } = render(
      <HiveClockHarness>
        <HiveRunsMap runs={[run]} onOpenRun={jest.fn()} />
        <HiveRunsMap runs={[run]} onOpenRun={jest.fn()} />
      </HiveClockHarness>,
    );

    const ids = Array.from(container.querySelectorAll("[id]")).map((el) => el.getAttribute("id")!);
    expect(ids.length).toBeGreaterThan(0);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("reports computed models via onModels and preserves R3 dwell across a fresh runs array identity (break: memo key)", () => {
    const onModels = jest.fn<void, [readonly ToolActsModel[]]>();
    const poll0 = FAILED_CALL.lines.slice(10, 11);
    const poll1 = FAILED_CALL.lines.slice(10, 13);
    const poll2 = FAILED_CALL.lines.slice(10, 15);

    const { rerender } = render(
      <HiveClockHarness>
        <HiveRunsMap runs={[makeRun(poll0)]} onOpenRun={jest.fn()} onModels={onModels} />
      </HiveClockHarness>,
    );
    rerender(
      <HiveClockHarness>
        <HiveRunsMap runs={[makeRun(poll1)]} onOpenRun={jest.fn()} onModels={onModels} />
      </HiveClockHarness>,
    );
    rerender(
      <HiveClockHarness>
        <HiveRunsMap runs={[makeRun(poll2)]} onOpenRun={jest.fn()} onModels={onModels} />
      </HiveClockHarness>,
    );

    const atPoll2 = onModels.mock.calls[onModels.mock.calls.length - 1][0][0];
    expect(atPoll2.shown?.state).toBe("failed");
    expect(atPoll2.lagMs).toBe(ACT_DWELL_MS);

    // Re-render with a brand-new `runs` array & object wrapper, same `poll2` lines reference.
    // A memo keyed on `runs` identity would recompute buildToolActs with prevShownId = failed sed
    // and collapse lagMs to 0.
    rerender(
      <HiveClockHarness>
        <HiveRunsMap runs={[makeRun(poll2)]} onOpenRun={jest.fn()} onModels={onModels} />
      </HiveClockHarness>,
    );

    const afterRerender = onModels.mock.calls[onModels.mock.calls.length - 1][0][0];
    expect(afterRerender.shown?.state).toBe("failed");
    expect(afterRerender.lagMs).toBe(ACT_DWELL_MS);
  });
});
