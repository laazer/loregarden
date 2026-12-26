/**
 * /machine/floor opens the Floor, and the tab bar says so.
 *
 * `lg-hive-workplace-900`, requirement **R9-c**. `machineTabFromPath` falls
 * through to `"capacity"` for anything unmatched, so a missed regex edit shows
 * the Capacity view at `/machine/floor` with no error, no warning and no blank
 * pane — a change that looks shipped. This is the test that catches it.
 *
 * Written before the tab exists.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { MachinePage } from "../MachinePage";

jest.mock("../../components/TopbarPageSlot", () => ({
  PageTopbar: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="topbar">{children}</div>
  ),
}));
const mockQueueStatus = jest.fn();
jest.mock("../../state/QueueStatusContext", () => ({
  useQueueStatus: () => mockQueueStatus(),
}));

const QUEUE_STATUS = {
  activeRuns: [],
  queuedRuns: [],
  lanes: [],
  stats: { active_count: 0, max_concurrent: 6, queued_count: 0 },
  estimatedClearSeconds: null,
  estimatedWaitSeconds: null,
  isWebSocket: true,
  loading: false,
  error: null,
  workspaces: [],
  workspacesLoading: false,
  onQueueEvent: () => () => {},
};

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/machine/*" element={<MachinePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockQueueStatus.mockReturnValue(QUEUE_STATUS);
});

describe("/machine/floor (R9-c)", () => {
  it("renders the Floor view", () => {
    renderAt("/machine/floor");

    expect(screen.getByTestId("machine-floor")).toBeInTheDocument();
  });

  it("marks Floor as the current tab", () => {
    renderAt("/machine/floor");

    expect(screen.getByRole("link", { name: "Floor" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("does not show the Capacity view there", () => {
    // The specific silent failure: a missed `MACHINE_TAB_PATH_RE` edit.
    renderAt("/machine/floor");

    expect(screen.queryByRole("heading", { name: "Needs attention" })).toBeNull();
  });

  it("offers Floor in the tab bar from every other Machine tab", () => {
    renderAt("/machine/lanes");

    expect(screen.getByRole("link", { name: "Floor" })).toHaveAttribute(
      "href",
      "/machine/floor",
    );
  });

  it("leaves the tab bar a nav of links, not a roving tab widget", () => {
    // `MachinePage.tsx:99-110` is a `<nav>` of `<Link>`s with `aria-current`,
    // natively tabbable; converting it would change four other tabs for no
    // criterion's benefit.
    renderAt("/machine/floor");

    expect(screen.queryAllByRole("tab")).toEqual([]);
    expect(screen.getByRole("navigation", { name: "Machine views" })).toBeInTheDocument();
  });

  it("notes the page's question in the topbar for the floor tab", () => {
    renderAt("/machine/floor");

    expect(screen.getByTestId("topbar").textContent).toMatch(/working|waiting/i);
  });
});
