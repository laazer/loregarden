/**
 * The fan-out panel: launch, then watch the attempts finish in the background.
 *
 * Launch returns with the attempts queued, so what matters is that the panel
 * re-reads the open group while any attempt is in flight, stops once all are
 * in, and that every failure reaches the operator rather than the console.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";

import { FANOUT_POLL_MS, StageFanoutPanel } from "../StageFanoutPanel";
import { stageFanoutApi, type FanoutGroup, type FanoutList } from "../../lib/stageFanoutApi";
import { useToastStore } from "../../state/toastStore";

jest.mock("../../lib/stageFanoutApi", () => ({
  stageFanoutApi: {
    list: jest.fn(),
    read: jest.fn(),
    launch: jest.fn(),
    promote: jest.fn(),
    decline: jest.fn(),
    fileDiff: jest.fn(),
  },
}));
jest.mock("../../api/client", () => ({ api: { cancelRun: jest.fn() } }));

const mockList = stageFanoutApi.list as jest.MockedFunction<typeof stageFanoutApi.list>;
const mockRead = stageFanoutApi.read as jest.MockedFunction<typeof stageFanoutApi.read>;
const mockLaunch = stageFanoutApi.launch as jest.MockedFunction<typeof stageFanoutApi.launch>;

const STAGES = [{ key: "implement", name: "Implement" }];

function attempt(index: number, status: string) {
  return {
    id: `attempt-${index}`,
    attempt_index: index,
    attempt_name: `Attempt ${index + 1}`,
    agent_run_id: `run-${index}`,
    worktree_id: `wt-${index}`,
    branch: `loregarden/lg-1-attempt-${index + 1}`,
    status,
    started_at: null,
    finished_at: null,
    failure_details: "",
  };
}

function group(statuses: string[]): FanoutGroup {
  return {
    id: "group-1",
    ticket_id: "ticket-1",
    stage_key: "implement",
    attempt_count: statuses.length,
    status: "open",
    outcome: "pending",
    winner_attempt_id: null,
    declined_reason: "",
    failure_summary: "",
    attempts: statuses.map((status, index) => attempt(index, status)),
    diffs: [],
  };
}

const NONE: FanoutList = { groups: [], open_group_id: null };
const openList = (g: FanoutGroup): FanoutList => ({ groups: [g], open_group_id: g.id });

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  }
  return render(<StageFanoutPanel ticketId="ticket-1" stages={STAGES} />, { wrapper: Wrapper });
}

beforeEach(() => {
  jest.clearAllMocks();
  useToastStore.setState({ toasts: [] });
});

afterEach(() => {
  jest.useRealTimers();
});

test("while the list loads, the panel says what is coming and offers no launcher yet", () => {
  mockList.mockReturnValue(new Promise(() => {}));

  renderPanel();

  expect(screen.getByText("Loading this ticket's fan-outs…")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Run \d attempts$/ })).not.toBeInTheDocument();
});

test("launching returns at once and the panel follows the attempts until they finish", async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const queued = group(["queued", "queued"]);
  mockList.mockResolvedValueOnce(NONE).mockResolvedValue(openList(queued));
  mockLaunch.mockResolvedValue(queued);
  mockRead
    .mockResolvedValueOnce(group(["running", "running"]))
    .mockResolvedValueOnce(group(["succeeded", "running"]))
    .mockResolvedValue(group(["succeeded", "failed"]));

  renderPanel();
  await userEvent.click(await screen.findByRole("button", { name: "Run 2 attempts" }));

  expect(mockLaunch).toHaveBeenCalledWith("ticket-1", { stage_key: "implement", attempt_count: 2 });
  expect(useToastStore.getState().toasts).toEqual([
    expect.objectContaining({ tone: "success", title: "Started 2 attempts at implement" }),
  ]);
  expect(await screen.findByRole("button", { name: "Stop Attempt 1" })).toBeInTheDocument();

  for (let tick = 0; tick < 3; tick += 1) {
    await act(async () => {
      jest.advanceTimersByTime(FANOUT_POLL_MS);
    });
  }
  await waitFor(() => expect(screen.getByTestId("fanout-attempt-1")).toHaveTextContent("failed"));
  expect(screen.queryByRole("button", { name: /^Stop/ })).not.toBeInTheDocument();

  // Every attempt is in: the polling stops.
  const reads = mockRead.mock.calls.length;
  await act(async () => {
    jest.advanceTimersByTime(FANOUT_POLL_MS * 3);
  });
  expect(mockRead).toHaveBeenCalledTimes(reads);
  expect(mockRead).toHaveBeenCalledWith("ticket-1", "group-1");
});

test("a refused launch is a toast naming why, and the launcher stays usable", async () => {
  mockList.mockResolvedValue(NONE);
  mockLaunch.mockRejectedValue(new Error("Ticket already has an unsettled fan-out"));

  renderPanel();
  const run = await screen.findByRole("button", { name: "Run 2 attempts" });
  await userEvent.click(run);

  await waitFor(() =>
    expect(useToastStore.getState().toasts).toEqual([
      expect.objectContaining({
        tone: "error",
        title: "Could not start the fan-out",
        message: "Ticket already has an unsettled fan-out",
      }),
    ]),
  );
  expect(run).toBeEnabled();
});

test("a list that will not load says so and offers a retry", async () => {
  mockList.mockRejectedValueOnce(new Error("server unreachable")).mockResolvedValue(NONE);

  renderPanel();

  expect(await screen.findByRole("alert")).toHaveTextContent("This ticket’s fan-outs didn’t load");
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("button", { name: "Run 2 attempts" })).toBeInTheDocument();
});

test("a failed poll is noted beside the attempts, which stay on screen", async () => {
  jest.useFakeTimers({ advanceTimers: true });
  mockList.mockResolvedValue(openList(group(["running", "running"])));
  mockRead.mockRejectedValue(new Error("connection reset"));

  renderPanel();
  expect(await screen.findByTestId("fanout-attempt-0")).toHaveTextContent("running");
  await act(async () => {
    jest.advanceTimersByTime(FANOUT_POLL_MS);
  });

  expect(await screen.findByTestId("fanout-refresh-failed")).toHaveTextContent("connection reset");
  expect(screen.getByTestId("fanout-attempt-0")).toBeInTheDocument();
});
