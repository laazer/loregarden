import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

import type { LivingMap as LivingMapData, MapItem } from "../../../api/livingMapApi";
import { ChatSideCard, type ChatWorkbenchState } from "../ChatSideCard";

const mockRefresh = jest.fn();
jest.mock("../../../api/livingMapApi", () => ({
  livingMapApi: { refresh: (...args: unknown[]) => mockRefresh(...args) },
}));

function item(overrides: Partial<MapItem>): MapItem {
  return {
    id: "i1",
    seq: 1,
    kind: "question",
    state: "open",
    source: "record",
    title: "A question",
    detail: "",
    topic_id: null,
    happened_at: "2026-12-14T10:00:00Z",
    message_id: "m1",
    card_kind: "qa",
    ...overrides,
  };
}

/** A thread with one of everything: a qa card, an agent's question, a plan, a ticket, and sent cards. */
const ITEMS: MapItem[] = [
  item({ id: "t1", seq: 1, kind: "topic", title: "Release checklist", card_kind: "ticket", message_id: "m1" }),
  item({ id: "p1", seq: 2, kind: "topic", title: "Agent todo list", card_kind: "todo_list", message_id: "m1" }),
  item({ id: "s1", seq: 3, kind: "task", state: "settled", title: "Cut the branch", card_kind: "todo_list", topic_id: "p1" }),
  item({ id: "s2", seq: 4, kind: "task", state: "open", title: "Tag it", card_kind: "todo_list", topic_id: "p1" }),
  item({ id: "q1", seq: 5, state: "waiting", title: "Ship on Friday?", topic_id: "t1", message_id: "m2" }),
  item({
    id: "o1",
    seq: 6,
    state: "settled",
    title: "Which print engine?",
    card_kind: "operator_question",
    detail: "approved",
    message_id: "m3",
  }),
  item({ id: "c1", seq: 7, kind: "card", state: "settled", title: "Release board", card_kind: "kanban", message_id: "m4", happened_at: "2026-12-14T10:05:00Z" }),
  item({ id: "c2", seq: 8, kind: "card", state: "settled", title: "pr cycle", card_kind: "pr_cycle", message_id: "m5", happened_at: "2026-12-14T10:06:00Z" }),
  item({ id: "c3", seq: 9, kind: "card", state: "settled", title: "pr cycle", card_kind: "pr_cycle", message_id: "m6", happened_at: "2026-12-14T10:07:00Z" }),
];

function map(items: MapItem[] = ITEMS, sources: LivingMapData["sources"] = []): LivingMapData {
  return { scope: "chat", scope_id: "chat-1", title: "Plan the release", items, sources };
}

const WORKBENCH: ChatWorkbenchState = {
  focus: { all_workspaces: false, workspaces: [], initiatives: [] },
  isGlobal: false,
  hostSlug: "loregarden",
  feature: null,
  featureLoading: false,
  chatBranch: null,
  loopWorkspaces: [],
  defaultLoopWorkspace: "",
  savingFocus: false,
  startingLoop: false,
  decidingCriteria: false,
  onSaveFocus: jest.fn(),
  onStartLoop: jest.fn(),
  onDecideCriteria: jest.fn(),
  onAddCriterion: jest.fn(),
};

function renderCard({
  sessionId = "chat-1",
  onJumpTo = jest.fn(),
  onOpenGallery = jest.fn(),
}: { sessionId?: string; onJumpTo?: jest.Mock; onOpenGallery?: jest.Mock } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
  render(
    <ChatSideCard
      overlay={false}
      prompts={[]}
      promptsDisabled={false}
      onPrompt={jest.fn()}
      onJumpTo={onJumpTo}
      onOpenGallery={onOpenGallery}
      onCollapse={jest.fn()}
      controls={null}
      workbench={WORKBENCH}
      sessionId={sessionId}
    />,
    { wrapper },
  );
  return { onJumpTo, onOpenGallery };
}

const mapCard = () => screen.getByRole("region", { name: "Map" });
const sectionToggle = (name: RegExp) => within(mapCard()).getByRole("button", { name });
const allLabels = () => [...mapCard().querySelectorAll(".chat-map-label")].map((node) => node.textContent);

beforeEach(() => {
  mockRefresh.mockReset();
});

describe("ChatSideCard's Map", () => {
  it("is one Map card where Map and Cards stood", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();

    await within(mapCard()).findByRole("button", { name: /Waits on you/ });
    expect(screen.queryByRole("region", { name: "Cards" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("region", { name: "Map" })).toHaveLength(1);
    expect(mockRefresh).toHaveBeenCalledWith("chat", "chat-1");
  });

  it("lists its four sections in order, only Waits on you open on arrival", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();

    await within(mapCard()).findByRole("button", { name: /Waits on you/ });
    const toggles = [...mapCard().querySelectorAll(".chat-map-section-toggle")];
    expect(toggles.map((t) => [t.textContent, t.getAttribute("aria-expanded")])).toEqual([
      ["Waits on you1", "true"],
      ["Open3", "false"],
      ["Settled2", "false"],
      ["Sent3", "false"],
    ]);
    expect(allLabels()).toEqual(["Ship on Friday?"]);
    expect(within(mapCard()).getByText("1 waits on you")).toBeInTheDocument();
  });

  it("lists a question card once, in its state, never also under Sent", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();
    await within(mapCard()).findByRole("button", { name: /Waits on you/ });

    for (const name of [/^Open/, /^Settled/, /^Sent/]) fireEvent.click(sectionToggle(name));

    const labels = allLabels();
    expect(labels.filter((label) => label === "Ship on Friday?")).toHaveLength(1);
    expect(labels.filter((label) => label === "Which print engine?")).toHaveLength(1);
    // Every item appears exactly once; the repeated PR cycle folds into one row.
    expect(labels).toEqual([
      "Ship on Friday?",
      "Release checklist",
      "Agent todo list",
      "Tag it",
      "Cut the branch",
      "Which print engine?",
      "PR cycle",
      "Release board",
    ]);
    const sent = within(mapCard()).getByRole("list", { name: "Sent: 3" });
    expect(within(sent).queryByText("Ship on Friday?")).not.toBeInTheDocument();
    expect(within(sent).getByText("×2")).toBeInTheDocument();
  });

  it("shows any row in the thread from its name, and the newest of a folded run", async () => {
    mockRefresh.mockResolvedValue(map());
    const { onJumpTo } = renderCard();

    const question = await within(mapCard()).findByRole("button", { name: /^Question.*Ship on Friday\?/ });
    fireEvent.click(question);
    expect(onJumpTo).toHaveBeenLastCalledWith("m2");
    expect(question).toHaveAttribute("title", "Answer in thread");

    fireEvent.click(sectionToggle(/^Sent/));
    // A card that names nothing is named once, by its kind.
    const pr = within(mapCard()).getByRole("button", { name: "PR cycle" });
    expect(pr).toHaveAttribute("title", "Show in thread");
    fireEvent.click(pr);
    expect(onJumpTo).toHaveBeenLastCalledWith("m6");
  });

  it("keeps the Gallery link and the sent count", async () => {
    mockRefresh.mockResolvedValue(map());
    const { onOpenGallery } = renderCard();

    expect(await within(mapCard()).findByRole("button", { name: /^Sent/ })).toHaveTextContent("3");
    fireEvent.click(within(mapCard()).getByRole("button", { name: "Gallery" }));
    expect(onOpenGallery).toHaveBeenCalled();
  });

  it("opens a row's details, and Escape closes them and hands focus back", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();
    await within(mapCard()).findByRole("button", { name: /Waits on you/ });
    fireEvent.click(sectionToggle(/^Settled/));

    const toggle = within(mapCard()).getByRole("button", { name: "Details: Which print engine?" });
    fireEvent.click(toggle);
    const detail = within(mapCard()).getByRole("region", { name: "Details: Which print engine?" });
    expect(detail).toHaveTextContent("Agent question · Settled");
    expect(detail).toHaveTextContent("approved");
    expect(toggle).toHaveAttribute("aria-controls", detail.id);

    fireEvent.keyDown(detail, { key: "Escape" });
    expect(within(mapCard()).queryByRole("region", { name: /Details/ })).not.toBeInTheDocument();
    expect(toggle).toHaveFocus();
  });

  it("focuses a topic: what hangs off it stays bright and the rest dims", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();
    await within(mapCard()).findByRole("button", { name: /Waits on you/ });
    fireEvent.click(sectionToggle(/^Open/));

    fireEvent.click(within(mapCard()).getByRole("button", { name: "Agent todo list", pressed: false }));

    const dim = [...mapCard().querySelectorAll(".chat-map-row.is-dim .chat-map-label")].map((n) => n.textContent);
    expect(dim).toEqual(["Ship on Friday?", "Release checklist"]);
  });

  it("filters a long map across every section", async () => {
    const many = Array.from({ length: 51 }, (_, i) =>
      item({ id: `c${i}`, seq: 20 + i, kind: "card", state: "settled", title: `Board ${i}`, card_kind: "kanban" }),
    );
    mockRefresh.mockResolvedValue(map([...ITEMS, ...many]));
    renderCard();

    const filter = await within(mapCard()).findByRole("textbox", { name: "Filter the map" });
    fireEvent.change(filter, { target: { value: "board 7" } });

    expect(allLabels()).toEqual(["Board 7"]);
    // The sections with no match say so rather than vanish.
    expect(within(mapCard()).getAllByText("Nothing here matches “board 7”.")).toHaveLength(3);
  });

  it("says what would be here before the chat exists, and when nothing is mapped yet", async () => {
    renderCard({ sessionId: "" });
    expect(within(mapCard()).getByText(/what waits on you, its plans and topics, and the tickets/)).toBeInTheDocument();
    expect(within(mapCard()).getByRole("button", { name: "Gallery" })).toBeInTheDocument();
    expect(mockRefresh).not.toHaveBeenCalled();
  });

  it("shows a skeleton while it loads, and says what failed with a retry", async () => {
    let fail: (error: Error) => void = () => {};
    mockRefresh.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    renderCard();
    expect(within(mapCard()).getByRole("status")).toHaveTextContent("Reading this map…");

    fail(new Error("database is locked"));
    const alert = await within(mapCard()).findByRole("alert");
    expect(alert).toHaveTextContent("database is locked");

    mockRefresh.mockResolvedValueOnce(map([]));
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await within(mapCard()).findByText(/are mapped here as they happen/)).toBeInTheDocument();
  });

  it("names a source it could not read", async () => {
    mockRefresh.mockResolvedValue(
      map(ITEMS, [{ name: "chat parts", count: 0, ok: false, error: "2 chat part(s) could not be read" }]),
    );
    renderCard();
    expect(await within(mapCard()).findByText("2 chat part(s) could not be read")).toBeInTheDocument();
  });
});
