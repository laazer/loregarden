import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";

import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type { WorkspaceSummary } from "../../api/types";
import { TopbarCrumbs, TopbarPageSlot, TopbarPageSlotProvider } from "../../components/TopbarPageSlot";
import { workspaceMetricsApi, type FileTiming, type WorkspaceMetrics } from "../../api/workspaceMetricsApi";
import { findUsabilityProblems } from "../../lib/usabilityCheck";
import liveFixture from "../../test/fixtures/workspace-metrics/loregarden-live.json";
import { renderWithRouter } from "../../test/renderWithRouter";
import { WorkspacesPage } from "../WorkspacesPage";

jest.mock("../../api/client");
jest.mock("../../api/workspaceMetricsApi", () => ({
  ...jest.requireActual("../../api/workspaceMetricsApi"),
  workspaceMetricsApi: { metrics: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;
const mockMetrics = workspaceMetricsApi.metrics as jest.MockedFunction<typeof workspaceMetricsApi.metrics>;
/**
 * The endpoint's answer for loregarden on the live database (read-only), 30
 * days to 2026-12-20: ~800 queue entries and ~740 pushes. No push had recorded
 * per-file times yet, so its file table is empty.
 */
const live = liveFixture as unknown as WorkspaceMetrics;

const WORKSPACE = { slug: "loregarden", name: "Loregarden" } as WorkspaceSummary;

function file(name: string, recent: number | null, previous: number | null, max: number): FileTiming {
  return { file: name, runs: 4, recent_median_seconds: recent, previous_median_seconds: previous, max_seconds: max };
}

function renderMetrics(path = "/workspaces/loregarden/metrics") {
  return renderWithRouter(
    <TopbarPageSlotProvider>
      <TopbarCrumbs />
      <TopbarPageSlot />
      <Routes>
        <Route path="/workspaces/*" element={<WorkspacesPage />} />
      </Routes>
    </TopbarPageSlotProvider>,
    { routerProps: { initialEntries: [path] } },
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.workspaces.mockResolvedValue([WORKSPACE]);
});

describe("WorkspaceMetricsPage", () => {
  it("answers whether the queue got slower: the recent median beside the week before", async () => {
    mockMetrics.mockResolvedValue(live);
    renderMetrics();

    const queue = await screen.findByRole("region", { name: /CI time per landing/ });
    expect(await within(queue).findByText("9m 5s")).toBeInTheDocument();
    expect(within(queue).getByText("+16%")).toHaveClass("wsm-change--slower");
    expect(within(queue).getByText(/7m 49s/)).toBeInTheDocument();
    expect(within(queue).getByRole("img", { name: /daily median from 2026-11-20 to 2026-12-20/ })).toBeInTheDocument();
    expect(mockMetrics).toHaveBeenCalledWith("loregarden", 30);
  });

  it("places bars on the calendar, so a day with no runs is a gap", async () => {
    const day = (date: string) => ({ day: date, runs: 1, median_seconds: 60, failed: 0, median_tests: null });
    mockMetrics.mockResolvedValue({
      ...live,
      merge_queue: { ...live.merge_queue, days: [day("2026-12-01"), day("2026-12-02"), day("2026-12-04")] },
    });
    renderMetrics();

    const chart = await screen.findByRole("img", { name: /CI time per landing, daily median/ });
    const xs = Array.from(chart.querySelectorAll("rect")).map((bar) => Number(bar.getAttribute("x")));
    // Four calendar days across the chart: the 3rd is empty, the 4th sits in the last slot.
    expect(xs).toEqual([1, 161, 481]);
  });

  it("puts every day's numbers in a real table for reading values", async () => {
    mockMetrics.mockResolvedValue(live);
    renderMetrics();

    const table = await screen.findByRole("table", { name: "Test time per push per UTC day, newest first", hidden: true });
    const rows = () => within(table).getAllByRole("row", { hidden: true }).slice(1);
    expect(rows()).toHaveLength(14);
    expect(within(rows()[0]).getByText("2026-12-20")).toBeInTheDocument();
    expect(within(table).getByRole("columnheader", { name: "Median tests", hidden: true })).toBeInTheDocument();
    expect(findUsabilityProblems(document.body)).toEqual([]);

    const pushSection = screen.getByRole("region", { name: /Test time per push/ });
    const more = within(pushSection).getByRole("button", {
      name: `Show ${live.pre_push.days.length - 14} earlier days`,
      hidden: true,
    });
    fireEvent.click(more);
    expect(rows()).toHaveLength(live.pre_push.days.length);
  });

  it("says why the file table is empty, without reading as an error", async () => {
    mockMetrics.mockResolvedValue(live);
    renderMetrics();

    expect(await screen.findByText(/No push in the last 30 days recorded per-file test times/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("sorts the slowest files by how much they grew, and re-sorts on a header", async () => {
    mockMetrics.mockResolvedValue({
      ...live,
      file_timed_runs: 12,
      slowest_files: [
        file("tests/test_steady.py", 40, 39, 44),
        file("tests/test_grew.py", 30, 10, 35),
        file("tests/test_new.py", 50, null, 50),
      ],
    });
    renderMetrics();

    const table = await screen.findByRole("table", { name: "Slowest test files in pre-push runs" });
    const names = () => within(table).getAllByRole("row").slice(1).map((row) => within(row).getAllByRole("cell")[0].textContent);
    expect(names()).toEqual(["tests/test_grew.py", "tests/test_steady.py", "tests/test_new.py"]);
    expect(within(table).getByRole("columnheader", { name: /Change/ })).toHaveAttribute("aria-sort", "descending");
    expect(within(table).getByText("+20.0s")).toBeInTheDocument();

    fireEvent.click(within(table).getByRole("button", { name: /Median, last 7 days/ }));

    expect(names()).toEqual(["tests/test_new.py", "tests/test_steady.py", "tests/test_grew.py"]);
    expect(within(table).getByRole("columnheader", { name: /Median, last 7 days/ })).toHaveAttribute(
      "aria-sort",
      "descending",
    );
  });

  it("lists the slowest first, without comparison columns, while no file has an earlier median", async () => {
    mockMetrics.mockResolvedValue({
      ...live,
      file_timed_runs: 13,
      slowest_files: Array.from({ length: 25 }, (_, i) => file(`tests/test_${i}.py`, i + 1, null, i + 1)),
    });
    renderMetrics();

    const table = await screen.findByRole("table", { name: "Slowest test files in pre-push runs" });
    expect(within(table).queryByRole("columnheader", { name: /Change|before/ })).toBeNull();
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(10);
    expect(rows[0]).toHaveTextContent("tests/test_24.py");
    fireEvent.click(screen.getByRole("button", { name: "Show 15 more" }));
    expect(within(table).getAllByRole("row").slice(1)).toHaveLength(25);
  });

  it("names the workspace in the title, and the budget on its own line", async () => {
    mockMetrics.mockResolvedValue(live);
    renderMetrics();

    expect(await screen.findByRole("heading", { level: 1, name: "Loregarden test times" })).toBeInTheDocument();
    const push = await screen.findByRole("region", { name: /Test time per push/ });
    expect(within(push).getByText("5m 0s budget")).toBeInTheDocument();
    // The tallest day, not the budget that tops the scale.
    expect(within(push).getByText(/^peak /)).not.toHaveTextContent("5m 0s");
  });

  it("asks for another window and keeps the last one on screen while it loads", async () => {
    mockMetrics.mockResolvedValueOnce(live);
    let answer: (value: WorkspaceMetrics) => void = () => {};
    mockMetrics.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    renderMetrics();
    await screen.findByRole("img", { name: /CI time per landing, daily median/ });

    fireEvent.change(screen.getByRole("combobox", { name: "Window" }), { target: { value: "90" } });

    await waitFor(() => expect(mockMetrics).toHaveBeenLastCalledWith("loregarden", 90));
    expect(screen.getByText("Updating…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refreshing…" })).toBeDisabled();
    answer({ ...live, window_days: 90 });
    await waitFor(() => expect(screen.queryByText("Updating…")).toBeNull());
  });

  it("names a workspace with no push log as empty, and an unreadable one as a failure", async () => {
    mockMetrics.mockResolvedValue({
      ...live,
      pre_push: { ...live.pre_push, source: "missing", detail: "No push has recorded a test run in /r/.git yet.", days: [] },
    });
    const { unmount } = renderMetrics();
    expect(await screen.findByText("No push has recorded a test run in /r/.git yet.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    unmount();

    mockMetrics.mockResolvedValue({
      ...live,
      pre_push: { ...live.pre_push, source: "unreadable", detail: "/r is not a readable git repository" },
    });
    renderMetrics();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not read the push run log: /r is not a readable git repository",
    );
  });

  it("draws a failed read in place, with what failed and a Retry", async () => {
    mockMetrics.mockRejectedValue(new ApiError(404, "Workspace not found: nope"));
    renderMetrics("/workspaces/nope/metrics");

    const [first] = await screen.findAllByRole("alert");
    expect(first).toHaveTextContent("Could not read this workspace's metrics");
    expect(first).toHaveTextContent("Workspace not found: nope");
    expect(within(first).getByRole("button", { name: "Retry" })).toBeEnabled();
  });

  it("is reached from the workspace dashboard path and links back to it", async () => {
    mockMetrics.mockResolvedValue(live);
    renderMetrics();
    expect(await screen.findByRole("link", { name: "Loregarden dashboard" })).toHaveAttribute(
      "href",
      "/workspaces/loregarden",
    );
  });
});
