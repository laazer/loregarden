import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

import { ApiError, api } from "../../../api/client";
import type { DriveView } from "../../../api/driveTypes";
import type { DoneLedger, InitiativePlan, LedgerItem } from "../../../api/initiativeApi";
import { DRIVE_TO_DONE_PROMPT } from "../../../lib/dockChatPrompts";
import { FinishCard } from "../workbench/FinishCard";

jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, api: { ...actual.api, initiativePlan: jest.fn() } };
});

const mockedApi = api as jest.Mocked<typeof api>;

const INITIATIVE = { id: "init-uuid", title: "Pre-TinkerCG" };

function wrap(ui: ReactElement, path = "/chat") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // A wrapper rather than JSX around `ui`, so `rerender` keeps the providers.
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>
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

function planWith(done: DoneLedger, paused = ""): InitiativePlan {
  return {
    done_ledger: done,
    autopilot: {
      enabled: !paused,
      paused_reason: paused,
      max_parallel: 4,
      in_flight: 1,
      available: true,
      stops: [],
      schedule: {},
    },
    drive: DRIVE_OFF,
  } as unknown as InitiativePlan;
}

const SOME_WORK = ledger({ total: 2, open_count: 2, open_by_status: { blocked: items("blk", 2) } });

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
    expect(alert).toHaveTextContent("Progress on main didn’t load");
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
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
    expect(screen.getByText(/Autopilot stopped itself: 3 blocked since it was turned on/)).toBeInTheDocument();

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

  it("asks Baxter to finish it, and holds it while a turn runs", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(ledger()));
    const onDrive = jest.fn();
    const { rerender } = wrap(
      <FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={onDrive} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Ask Baxter to finish this" }));
    expect(onDrive).toHaveBeenCalledWith(DRIVE_TO_DONE_PROMPT);

    rerender(<FinishCard initiatives={[INITIATIVE]} busy onDrive={onDrive} />);
    expect(screen.getByRole("button", { name: "Baxter is working…" })).toBeDisabled();
  });
});

describe("FinishCard's switches for unattended work", () => {
  beforeEach(() => mockedApi.initiativePlan.mockReset());

  it("shows them in a chat that has no other place for them", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />);
    expect(await screen.findByRole("switch", { name: "Start ready tickets" })).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Wake Baxter when work stalls" })).toBeInTheDocument();
  });

  it("leaves them to the initiative's Baxter tab, which has them above the thread", async () => {
    mockedApi.initiativePlan.mockResolvedValue(planWith(SOME_WORK));
    wrap(<FinishCard initiatives={[INITIATIVE]} busy={false} onDrive={jest.fn()} />, "/initiatives/init-x-1/drive/s1");
    expect(await screen.findByText("0 of 2 on main")).toBeInTheDocument();
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ask Baxter to finish this" })).not.toBeInTheDocument();
  });
});
