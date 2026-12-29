import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import { mergeQueueApi, type MergeQueueOverview } from "../../../api/mergeQueueApi";
import overviewFixture from "../../../test/fixtures/prod-shape/merge-queue-overview.json";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { HomeLanding } from "../HomeLanding";

jest.mock("../../../api/mergeQueueApi", () => ({
  ...jest.requireActual("../../../api/mergeQueueApi"),
  mergeQueueApi: { overview: jest.fn(), entry: jest.fn(), retry: jest.fn(), withdraw: jest.fn() },
}));

const mockQueue = mergeQueueApi as jest.Mocked<typeof mergeQueueApi>;
const prodShape = overviewFixture as unknown as MergeQueueOverview;
const entries = prodShape.queues[0].entries;
/** The fixture's timestamps are pinned to 2026-09-28T00:00Z. */
const NOW = new Date("2026-09-28T00:10:00Z");

beforeEach(() => {
  jest.resetAllMocks();
  const head = entries.find((entry) => entry.is_head);
  if (!head) throw new Error("the fixture has no head");
  mockQueue.entry.mockResolvedValue({ ...head, checks: [], checks_live: true });
});

function render(onOpenTicket = jest.fn()) {
  return renderWithRouter(<HomeLanding now={NOW} onOpenTicket={onOpenTicket} />);
}

describe("HomeLanding", () => {
  it("hangs what is in line on the branch, drops what failed, and leaves withdrawals and landings off", async () => {
    mockQueue.overview.mockResolvedValue(prodShape);
    render();

    const line = await screen.findByRole("list", { name: /In line/ });
    const live = entries.filter((entry) => ["queued", "staging", "testing", "merging"].includes(entry.state));
    const failed = entries.filter((entry) => ["failed", "timed_out"].includes(entry.state));
    expect(within(line).getAllByRole("button")).toHaveLength(live.length);
    expect(within(screen.getByRole("list", { name: /Stopped/ })).getAllByRole("button")).toHaveLength(failed.length);
    expect(screen.getByText(`${live.length} in line · ${failed.length} failed`)).toBeInTheDocument();
  });

  it("reads out the first failure until another entry is picked", async () => {
    const failed = entries.find((entry) => entry.state === "failed");
    if (!failed) throw new Error("the fixture has no failed entry");
    const many = Array.from({ length: 12 }, (_, n) => ({ ...failed, id: `f${n}`, pr_number: 100 + n, can_retry: true }));
    mockQueue.overview.mockResolvedValue({ queues: [{ ...prodShape.queues[0], entries: many }] });
    render();

    const detail = await screen.findByRole("group", { name: "Pull request #100" });
    expect(within(detail).getByRole("button", { name: /Retry PR #100/ })).toBeInTheDocument();
    const fifth = screen.getByRole("button", { name: /^PR #105,/ });
    fireEvent.click(fifth);

    expect(fifth).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByRole("button", { name: /^Retry PR/ }).map((button) => button.getAttribute("aria-label"))).toEqual([
      "Retry PR #105 in the merge queue",
    ]);
  });

  it("shows the head's recorded checks without asking GitHub", async () => {
    mockQueue.overview.mockResolvedValue(prodShape);
    render();
    const head = entries.find((entry) => entry.is_head);
    if (!head) throw new Error("the fixture has no head");

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^PR #${head.pr_number},`) }));
    await waitFor(() => expect(mockQueue.entry).toHaveBeenCalledWith(head.id, false));
    expect(mockQueue.entry.mock.calls.every(([, live]) => live === false)).toBe(true);
  });

  it("opens a tree's ticket from its name", async () => {
    mockQueue.overview.mockResolvedValue(prodShape);
    const onOpenTicket = jest.fn();
    render(onOpenTicket);
    const tree = entries.find((entry) => entry.ticket_id !== null && entry.state === "queued");
    if (!tree) throw new Error("the fixture has no queued tree");

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^PR #${tree.pr_number},`) }));
    fireEvent.click(screen.getByRole("button", { name: tree.ticket_title }));
    expect(onOpenTicket).toHaveBeenCalledWith(tree.ticket_id);
  });

  it("keeps each workspace's queue on its own tree", async () => {
    const loregarden = prodShape.queues[0];
    const head = entries.find((entry) => entry.is_head);
    if (!head) throw new Error("the fixture has no head");
    const other = { ...loregarden, workspace_slug: "lore-eden", entries: [{ ...head, id: "other", pr_number: 88 }] };
    const quiet = { ...loregarden, workspace_slug: "blobert", entries: [] };
    mockQueue.overview.mockResolvedValue({ queues: [quiet, loregarden, other] });
    render();

    const theirs = await screen.findByRole("group", { name: /^lore-eden/ });
    const lineOf = (group: HTMLElement) => within(within(group).getByRole("list", { name: /In line/ })).getAllByRole("button");
    expect(lineOf(theirs).map((button) => button.getAttribute("aria-label"))).toEqual([expect.stringMatching(/^PR #88,/)]);
    expect(lineOf(screen.getByRole("group", { name: /^loregarden/ }))[0]).toHaveAccessibleName(
      new RegExp(`^PR #${head.pr_number},`),
    );
    const grove = screen.getByRole("list", { name: "Workspaces with nothing in line" });
    expect(within(grove).getAllByRole("link").map((link) => link.textContent)).toEqual(["blobert"]);
  });

  it("says what landed when nothing is in line", async () => {
    const landedOnly = { queues: [{ ...prodShape.queues[0], entries: entries.filter((entry) => entry.state === "merged") }] };
    mockQueue.overview.mockResolvedValue(landedOnly);
    render();

    await screen.findByRole("list", { name: "Workspaces with nothing in line" });
    expect(screen.getByText(/landed in 24h/).textContent).toBe(`${landedOnly.queues[0].entries.length} landed in 24h`);
  });

  it("names a failed read instead of an empty card", async () => {
    mockQueue.overview.mockRejectedValue(new ApiError(500, "database is locked"));
    render();

    expect(await screen.findByText(/Couldn't read the merge queue: .*database is locked/)).toBeTruthy();
    expect(screen.queryByRole("list")).toBeNull();
  });
});
