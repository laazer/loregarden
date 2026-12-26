import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";

import { api } from "../../../../api/client";
import type { RunLog, TicketDetail, TicketLedger } from "../../../../api/types";
import { RECENT_FINISH_MS } from "../../../../lib/hive/agentMap";
import type { Clock } from "../../../../lib/wallClock";
import { HiveAgentMap } from "../HiveAgentMap";
import { HiveClockProvider } from "../HiveClock";

jest.mock("../../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;
const ticket = { id: "t-clock-map" } as TicketDetail;

describe("HiveAgentMap uses injected clock for attempt selection and act age (AC6)", () => {
  it("changes recent-finish attempt selection when the fake clock moves, not with real Date.now", async () => {
    const finishedAtMs = Date.parse("2026-11-20T10:00:00Z");
    const ledgerData: TicketLedger = {
      visits: [
        {
          stage_key: "implement",
          visit_number: 1,
          status: "running",
          is_parallel: false,
          attempts: [
            {
              run_id: "r-active",
              run_code: "run_active",
              agent_id: "backend_implementer",
              skill_name: "",
              status: "running",
              started_at: "2026-11-20T09:59:00Z",
              finished_at: null,
              duration_seconds: null,
              error_tail: "",
            },
            {
              run_id: "r-recent",
              run_code: "run_recent",
              agent_id: "static_qa",
              skill_name: "",
              status: "succeeded",
              started_at: "2026-11-20T09:58:00Z",
              finished_at: new Date(finishedAtMs).toISOString(),
              duration_seconds: 60,
              error_tail: "",
            },
          ],
        },
      ],
      total_runs: 2,
      reworked_stages: [],
      total_seconds: 60,
    };

    const emptyLog = (id: string, code: string): RunLog => ({
      id,
      run_code: code,
      agent_id: id === "r-active" ? "backend_implementer" : "static_qa",
      skill_name: "",
      stage_key: "implement",
      status: id === "r-active" ? "running" : "succeeded",
      command: "",
      adapter: "claude",
      call_lines_expected: true,
      started_at: "2026-11-20T09:59:00Z",
      finished_at: null,
      lines: [],
      live: null,
      stderr: "",
      transport: "",
      attach_command: "",
    });

    mockApi.ticketLedger.mockResolvedValue(ledgerData);
    mockApi.runLog.mockImplementation(async (runId: string) =>
      emptyLog(runId, runId === "r-active" ? "run_active" : "run_recent"),
    );

    // Real Date.now() is pinned far in the future; if HiveAgentMap reads Date.now(),
    // r-recent would be excluded even when the fake clock is within RECENT_FINISH_MS.
    const realNowSpy = jest.spyOn(Date, "now").mockReturnValue(finishedAtMs + RECENT_FINISH_MS * 10);

    try {
      let fakeNow = finishedAtMs + RECENT_FINISH_MS / 2;
      const clock: Clock = { now: () => fakeNow };
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

      const { unmount } = render(
        <QueryClientProvider client={client}>
          <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="map-test">
            <HiveAgentMap ticket={ticket} />
          </HiveClockProvider>
        </QueryClientProvider>,
      );

      // Within RECENT_FINISH_MS on the fake clock: both active and recently-finished runs appear.
      await waitFor(() => {
        expect(screen.getByRole("button", { name: /run_recent/i })).toBeInTheDocument();
      });
      unmount();

      // Advance fake clock past RECENT_FINISH_MS: r-recent drops out.
      fakeNow = finishedAtMs + RECENT_FINISH_MS * 2;
      const client2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(
        <QueryClientProvider client={client2}>
          <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="map-test">
            <HiveAgentMap ticket={ticket} />
          </HiveClockProvider>
        </QueryClientProvider>,
      );

      await waitFor(() => {
        expect(screen.getByRole("button", { name: /run_active/i })).toBeInTheDocument();
      });
      expect(screen.queryByRole("button", { name: /run_recent/i })).toBeNull();
    } finally {
      realNowSpy.mockRestore();
    }
  });
});
