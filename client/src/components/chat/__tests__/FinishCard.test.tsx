import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

import { ApiError, api } from "../../../api/client";
import type { DriveView, DriveWake } from "../../../api/driveTypes";
import type { DoneLedger, InitiativePlan, LedgerItem } from "../../../api/initiativeApi";
import { DRIVE_TO_DONE_PROMPT } from "../../../lib/dockChatPrompts";
import { FinishCard } from "../workbench/FinishCard";

jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, api: { ...actual.api, initiativePlan: jest.fn(), setDrive: jest.fn(), setAutopilot: jest.fn() } };
});

const mockedApi = api as jest.Mocked<typeof api>;

const INITIATIVE = { id: "init-uuid", title: "Pre-TinkerCG" };

function wrap(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // A wrapper rather than JSX around `ui`, so `rerender` keeps the providers.
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
  return render(ui, { wrapper });
}

function items(prefix: string, n: number): LedgerItem[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `${prefix}-${i}`,
    external_id: `${prefix}-${i}`,
    title: `${prefix} ${i}`,
  }));
}

function ledger(overrides: Partial<DoneLedger> = {}): DoneLedger {
  return {
    on_base: [],
    landed_not_on_base: [],
    done_not_landed: [],
    dropped: [],
    open_by_status: {},
    total: 0,
    open_count: 0,
    finished: false,
    ...overrides,
  };
}

const DRIVE_OFF: DriveView = {
  enabled: false,
  stopped_reason: "",
  has_thread: true,
  available: true,
  last_wake: null,
};

function planWith(done: DoneLedger, paused = "", drive: Partial<DriveView> = {}): InitiativePlan {
  return {
    done_ledger: done,
    autopilot: { enabled: !paused, paused_reason: paused, max_parallel: 4, in_flight: 1 },
    drive: { ...DRIVE_OFF, ...drive },
  } as unknown as InitiativePlan;
}

const SOME_WORK = ledger({ total: 2, open_count: 2, open_by_status: { blocked: items("blk", 2) } });

function wake(overrides: Partial<DriveWake> = {}): DriveWake {
  return {
    id: "w1",
    trigger: "autopilot_paused",
    conditions: [],
    outcome: "no_progress",
    moves: [],
    ledger_before: null,
    ledger_after: null,
    note: "",
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    settled_at: null,
    ...overrides,
  };
}

describe("FinishCard", () => {
  beforeEach(() => mockedApi.initiativePlan.mockReset());

  it("renders nothing when the chat is on no initiative", () => {
    const { container } = wrap(<FinishCard initiatives={[]} busy={false} onDrive={jest.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says it is counting while the plan loads", () => {
    mockedApi.initiativePlan.mockReturnValue(new Promise(() => {}));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);
    expect(screen.getByText(/Counting what is on main for Pre-TinkerCG/)).toBeInTheDocument();
  });

  it("names a failed load and retries it", async () => {
    mockedApi.initiativePlan.mockRejectedValueOnce(new ApiError(500, "plan exploded"));
    mockedApi.initiativePlan.mockResolvedValueOnce(planWith(ledger({ total: 1, open_count: 1, open_by_status: { ready: items("r", 1) } })));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/plan exploded/);
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("0 of 1 on main")).toBeInTheDocument();
  });

  it("says so when the initiative has no work yet", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(ledger()));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);
    expect(await screen.findByText(/has no work items yet/)).toBeInTheDocument();
  });

  it("counts only work on main as progress, and names the gaps first", async () => {
    mockedApi.initiativePlan.mockResolvedValue(
      planWith(
        ledger({
          on_base: items("main", 3),
          dropped: items("wont", 1),
          landed_not_on_base: items("landed", 6),
          done_not_landed: items("rollup", 2),
          open_by_status: { blocked: items("blk", 1), ready: items("rdy", 40) },
          total: 53,
          open_count: 41,
        }),
        "3 blocked since it was turned on",
      ),
    );
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    // 3 on main + 1 won't-do: the 8 marked done without reaching main are not progress.
    expect(await screen.findByText("4 of 53 on main")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "4 of 53 work items settled on main" })).toHaveAttribute("value", "4");
    expect(screen.getByText(/paused: 3 blocked since it was turned on/)).toBeInTheDocument();

    const headings = screen.getAllByRole("heading", { level: 4 }).map((h) => h.textContent);
    expect(headings).toEqual([
      "Landed, not on main 6",
      "Done, no landing recorded 2",
      "Blocked 1",
      "Ready 40",
    ]);
    // A gap names its first tickets and counts the rest; ready work is only counted.
    expect(screen.getByRole("button", { name: "landed-0" })).toBeInTheDocument();
    expect(screen.getByText("and 2 more")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "rdy-0" })).not.toBeInTheDocument();
  });

  it("says finished only when every item is settled on main", async () => {
    mockedApi.initiativePlan.mockResolvedValue(
      planWith(ledger({ on_base: items("main", 2), total: 2, finished: true })),
    );
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);
    expect(await screen.findByText("finished")).toBeInTheDocument();
  });

  it("sends the drive prompt, and holds it while a turn runs", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(ledger()));
    const onDrive = jest.fn();
    const { rerender } = wrap(
      <FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={onDrive} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Drive to done" }));
    expect(onDrive).toHaveBeenCalledWith(DRIVE_TO_DONE_PROMPT);

    rerender(<FinishCard initiatives={[INITIATIVE]} busy onDrive={onDrive} />);
    expect(screen.getByRole("button", { name: "Baxter is working…" })).toBeDisabled();
  });
});

describe("FinishCard's Drive switch", () => {
  beforeEach(() => {
    mockedApi.initiativePlan.mockReset();
    mockedApi.setDrive.mockReset();
  });

  it("is off by default and turns Drive on for this initiative", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK));
    mockedApi.setDrive.mockResolvedValue(planWith(SOME_WORK, "", { enabled: true }));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    const toggle = await screen.findByRole("switch", { name: "Drive off" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    fireEvent.click(toggle);

    await waitFor(() => expect(mockedApi.setDrive).toHaveBeenCalledWith("init-uuid", true));
    const on = await screen.findByRole("switch", { name: "Drive on" });
    expect(on).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("Drive has not needed to wake the thread yet.")).toBeInTheDocument();
  });

  it("holds the switch and says what it is doing while the change is in flight", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK));
    mockedApi.setDrive.mockReturnValue(new Promise(() => {}));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    fireEvent.click(await screen.findByRole("switch", { name: "Drive off" }));

    const pending = await screen.findByRole("switch", { name: "Turning Drive on…" });
    expect(pending).toBeDisabled();
    fireEvent.click(pending);
    expect(mockedApi.setDrive).toHaveBeenCalledTimes(1);
  });

  it("leaves the switch as the server has it when the change fails", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK));
    mockedApi.setDrive.mockRejectedValue(new ApiError(500, "drive exploded"));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    fireEvent.click(await screen.findByRole("switch", { name: "Drive off" }));

    const toggle = await screen.findByRole("switch", { name: "Drive off" });
    expect(toggle).not.toBeDisabled();
    expect(toggle).toHaveAttribute("aria-checked", "false");
  });

  it("names why Drive stopped itself, and the last wake", async () => {
    mockedApi.initiativePlan.mockResolvedValue(
      planWith(SOME_WORK, "", {
        stopped_reason: "the last 3 wakes moved nothing on the ledger",
        last_wake: wake({ outcome: "stopped_no_progress", trigger: null }),
      }),
    );
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    expect(
      await screen.findByText(/Drive stopped itself: the last 3 wakes moved nothing on the ledger/),
    ).toBeInTheDocument();
    expect(screen.getByText("Last wake 5m ago: Drive · Stopped: no progress")).toBeInTheDocument();
  });

  it("shows the last wake's trigger and outcome while on", async () => {
    mockedApi.initiativePlan.mockResolvedValue(
      planWith(SOME_WORK, "", { enabled: true, last_wake: wake({ outcome: "progress" }) }),
    );
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    expect(
      await screen.findByText("Last wake 5m ago: Autopilot breaker tripped · Moved the ledger"),
    ).toBeInTheDocument();
  });

  it("cannot be turned on without a thread to wake", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK, "", { has_thread: false }));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    const toggle = await screen.findByRole("switch", { name: "Drive off" });
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveAttribute("title", expect.stringMatching(/Open a chat focused on this initiative/));
  });
});

describe("FinishCard's run-at-once cap", () => {
  beforeEach(() => {
    mockedApi.initiativePlan.mockReset();
    mockedApi.setAutopilot.mockReset();
  });

  it("shows the plan's cap and saves a new one with the autopilot off", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK, "paused"));
    const saved = planWith(SOME_WORK, "paused");
    (saved.autopilot as { max_parallel: number }).max_parallel = 2;
    mockedApi.setAutopilot.mockResolvedValue(saved);
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    const cap = await screen.findByRole("combobox", { name: "Most tickets that run at once" });
    expect(cap).toHaveValue("4");
    expect(screen.getByText("1 running · caps the autopilot and this chat")).toBeInTheDocument();
    fireEvent.change(cap, { target: { value: "2" } });

    await waitFor(() =>
      expect(mockedApi.setAutopilot).toHaveBeenCalledWith("init-uuid", { max_parallel: 2 }),
    );
    await waitFor(() => expect(cap).toHaveValue("2"));
  });

  it("holds the picker while the change is in flight, and keeps the server's cap when it fails", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK));
    let reject: (e: unknown) => void = () => {};
    mockedApi.setAutopilot.mockReturnValue(new Promise((_, no) => (reject = no)));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);

    const cap = await screen.findByRole("combobox", { name: "Most tickets that run at once" });
    fireEvent.change(cap, { target: { value: "8" } });

    await waitFor(() => expect(cap).toBeDisabled());
    expect(screen.getByText("Saving…")).toBeInTheDocument();
    reject(new ApiError(500, "cap exploded"));
    await waitFor(() => expect(cap).not.toBeDisabled());
    expect(cap).toHaveValue("4");
  });
});
