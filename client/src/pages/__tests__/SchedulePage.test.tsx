import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { SchedulePage } from "../SchedulePage";
import { fetchWaitingBoard, type WaitingBoard, type WaitingRow } from "../../api/waitingApi";
import { SidebarWorkspaceProvider } from "../../state/SidebarWorkspaceContext";
import { pushToast } from "../../state/toastStore";

/**
 * lg-living-map-3462 — the Schedule page's states, and where it puts what the
 * server sends: dated waits on the grid, overdue ones pinned above, undated
 * ones in their group, and a long group collapsed behind "Show all".
 */

jest.mock("../../api/waitingApi", () => ({
  ...jest.requireActual("../../api/waitingApi"),
  fetchWaitingBoard: jest.fn(),
}));
jest.mock("../../state/toastStore", () => ({
  ...jest.requireActual("../../state/toastStore"),
  pushToast: jest.fn(),
}));

const mockFetch = fetchWaitingBoard as jest.Mock;

function row(key: string, source: WaitingRow["source"], extra: Partial<WaitingRow> = {}): WaitingRow {
  return {
    key,
    source,
    ticket: { id: `id-${key}`, external_id: `lg-${key}`, title: `title ${key}` },
    text: `text ${key}`,
    ...extra,
  };
}

function wait(key: string, overdue: boolean, wakeOn: string | null): WaitingRow {
  return row(key, "wait", {
    wait: {
      id: key,
      kind: wakeOn ? "date" : "person",
      reason: `text ${key}`,
      wake_at: wakeOn ? `${wakeOn}T00:00:00+00:00` : null,
      wake_on: wakeOn,
      waits_for: null,
    pull_request: null,
      created_at: "2026-12-22T00:00:00+00:00",
      overdue,
    },
  });
}

/** The live loregarden shape on 2026-12-22: 263 blockers in the ticket group. */
const BOARD: WaitingBoard = {
  workspace: "loregarden",
  now: "2027-01-18T09:00:00+00:00",
  dated: [wait("overdue", true, "2027-01-10"), wait("ahead", false, "2099-01-18")],
  overdue: 1,
  groups: {
    you: [wait("person", false, null), row("question", "question", { approval_id: "a1" })],
    ticket: Array.from({ length: 263 }, (_, i) =>
      row(`blocker-${i}`, "prerequisite", { held_count: 263 - i }),
    ),
    outside: [],
  },
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SidebarWorkspaceProvider slug="loregarden">
          <SchedulePage />
        </SidebarWorkspaceProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function section(name: RegExp) {
  return screen.getByRole("region", { name });
}

beforeEach(() => {
  mockFetch.mockReset();
  (pushToast as jest.Mock).mockReset();
});

it("shows the month's shape while the board loads", () => {
  mockFetch.mockReturnValue(new Promise(() => {}));
  renderPage();

  expect(screen.getByText("Loading what is waiting…")).toBeInTheDocument();
});

it("says nothing is waiting, with the way to the board, when nothing is", async () => {
  mockFetch.mockResolvedValue({
    ...BOARD,
    dated: [],
    overdue: 0,
    groups: { you: [], ticket: [], outside: [] },
  });
  renderPage();

  expect(await screen.findByText(/Nothing is waiting/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open the board" })).toHaveAttribute("href", "/work-items");
});

it("says what failed on the page, without a toast beside it, and retries", async () => {
  mockFetch.mockRejectedValueOnce(new Error("502 Bad Gateway"));
  mockFetch.mockResolvedValueOnce(BOARD);
  renderPage();

  expect(await screen.findByRole("alert")).toHaveTextContent("The schedule didn’t load");
  expect(pushToast).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("grid", { name: "Wake dates" })).toBeInTheDocument();
});

it("pins overdue waits above, and puts undated ones in their groups", async () => {
  mockFetch.mockResolvedValue(BOARD);
  renderPage();

  const overdue = await screen.findByRole("region", { name: /Past their wake date/ });
  expect(within(overdue).getByText("lg-overdue")).toBeInTheDocument();
  expect(within(overdue).queryByText("lg-ahead")).toBeNull();

  const you = section(/Waiting on you/);
  expect(within(you).getByText("lg-person")).toBeInTheDocument();
  expect(within(you).getByRole("link", { name: "Answer" })).toBeInTheDocument();
  expect(within(section(/Waiting outside/)).getByText("Nothing waits on anyone outside")).toBeInTheDocument();
});

it("collapses a long group to its first ten, and filters it once open", async () => {
  mockFetch.mockResolvedValue(BOARD);
  renderPage();

  const group = await screen.findByRole("region", { name: /Waiting on another ticket/ });
  expect(within(group).getAllByRole("listitem")).toHaveLength(10);
  expect(within(group).getByText("lg-blocker-0")).toBeInTheDocument(); // most held first

  fireEvent.click(within(group).getByRole("button", { name: "Show all 263" }));
  expect(within(group).getAllByRole("listitem")).toHaveLength(263);
  fireEvent.change(within(group).getByLabelText("Filter"), { target: { value: "blocker-26" } });
  // blocker-26 and blocker-260..262
  expect(within(group).getAllByRole("listitem")).toHaveLength(4);
});
