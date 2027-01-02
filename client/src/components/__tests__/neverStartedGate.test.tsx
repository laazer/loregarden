import { render, screen, waitFor } from "@testing-library/react";

import { api } from "../../api/client";
import type { CIRunResult } from "../../api/client";
import { CIApprovalGateCheck, isCIBlocking } from "../CIApprovalGateCheck";

/**
 * The approval gate and the CI poll on a check run GitHub refused
 * (lg-carry-product-3563, criterion 9). Both sites were missed by the plan's
 * census, and both fail silently:
 *
 * * `CIApprovalGateCheck` is an if-chain over five literals with a bare
 *   `return null` tail — an empty pane where the gate's reading should be.
 * * `isCIBlocking` is `=== "failing" || === "pending"`, so a refused CI reads as
 *   not blocking an approval. The spec left delete-vs-fix to the implementer;
 *   criterion 9 says only that it must not be left wrong. These tests hold for
 *   either choice: if it is deleted, the import fails and the decision is taken.
 * * `useCIStatus` stops polling on `passing` and `skipped` only, so a refusal
 *   would be re-read every 10 seconds forever — a poll no answer can change.
 */
const NEVER_STARTED: CIRunResult["status"] = "never_started";

jest.mock("../../api/client", () => ({
  api: { ciStatus: jest.fn() },
}));

const mockApi = api as unknown as { ciStatus: jest.Mock };

function result(status: CIRunResult["status"]): CIRunResult {
  return {
    id: "r1",
    ticket_id: "t1",
    status,
    failure_summary:
      "3 failing check(s): Server, Client, Gates (PR diff). GitHub refused to run them.",
    head_sha: "a".repeat(40),
  } as unknown as CIRunResult;
}

beforeEach(() => {
  jest.resetAllMocks();
  mockApi.ciStatus.mockResolvedValue({ ci_status: result(NEVER_STARTED), auto_fix_history: [] });
});

describe("CIApprovalGateCheck on a refused check run", () => {
  it("renders something rather than an empty pane", async () => {
    const { container } = render(<CIApprovalGateCheck ticketId="t1" />);
    await waitFor(() => expect(mockApi.ciStatus).toHaveBeenCalled());
    await waitFor(() => expect(container.querySelector(".ci-check")).not.toBeNull());
  });

  it("does not claim the tests failed", async () => {
    render(<CIApprovalGateCheck ticketId="t1" />);
    await waitFor(() => expect(mockApi.ciStatus).toHaveBeenCalled());
    expect(screen.queryByText("CI Tests Failing")).toBeNull();
    expect(screen.queryByText("CI Tests Passing")).toBeNull();
  });

  it("still reads a real failure as failing", async () => {
    mockApi.ciStatus.mockResolvedValue({ ci_status: result("failing"), auto_fix_history: [] });
    render(<CIApprovalGateCheck ticketId="t1" />);
    expect(await screen.findByText("CI Tests Failing")).toBeInTheDocument();
  });
});

describe("isCIBlocking", () => {
  it("does not read a refused CI as not blocking", () => {
    // `false` is the silent wrong answer: an approval gate that lets a PR
    // nothing verified through without saying it did.
    expect(isCIBlocking({ status: NEVER_STARTED })).not.toBe(false);
  });

  it("still blocks on failing and pending, and not on passing", () => {
    expect(isCIBlocking({ status: "failing" })).toBe(true);
    expect(isCIBlocking({ status: "pending" })).toBe(true);
    expect(isCIBlocking({ status: "passing" })).toBe(false);
  });

  it("still answers for no CI at all", () => {
    expect(isCIBlocking(null)).toBe(false);
    expect(isCIBlocking(undefined)).toBe(false);
  });
});

describe("useCIStatus's poll guard", () => {
  /**
   * A spy on `setInterval` rather than a clock: the question is whether a repeat
   * is ARMED, and arming it is the defect. Advancing a fake clock under
   * `waitFor` only asks the same thing through two more moving parts, and the
   * suite's clock-hermeticity guard refuses a real wait outright.
   */
  function intervalsArmed(): number {
    const spy = jest.spyOn(window, "setInterval");
    return spy.mock.calls.filter(([, delay]) => delay === 10_000).length;
  }

  afterEach(() => jest.restoreAllMocks());

  it("arms no repeat for a refusal: no answer a poll can fetch will change it", async () => {
    jest.spyOn(window, "setInterval");
    render(<CIApprovalGateCheck ticketId="t1" />);
    await waitFor(() => expect(mockApi.ciStatus).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByText("CI Tests Passing")).toBeNull());
    expect(intervalsArmed()).toBe(0);
  });

  it("still arms the ten-second repeat for a pending CI", async () => {
    mockApi.ciStatus.mockResolvedValue({ ci_status: result("pending"), auto_fix_history: [] });
    jest.spyOn(window, "setInterval");
    render(<CIApprovalGateCheck ticketId="t1" />);
    expect(await screen.findByText("CI Tests Running")).toBeInTheDocument();
    await waitFor(() => expect(intervalsArmed()).toBeGreaterThan(0));
  });

  it("arms no repeat once CI passes", async () => {
    mockApi.ciStatus.mockResolvedValue({ ci_status: result("passing"), auto_fix_history: [] });
    jest.spyOn(window, "setInterval");
    render(<CIApprovalGateCheck ticketId="t1" />);
    expect(await screen.findByText("CI Tests Passing")).toBeInTheDocument();
    expect(intervalsArmed()).toBe(0);
  });
});
