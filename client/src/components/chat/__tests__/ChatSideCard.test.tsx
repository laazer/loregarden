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
    card_kind: null,
    card_keys: [],
    ...overrides,
  };
}

/** A thread whose turns sent a ticket card twice, a plan, a question card, an agent's question and a board. */
const ITEMS: MapItem[] = [
  item({ id: "t1", seq: 1, kind: "topic", title: "Release checklist", card_kind: "ticket", card_keys: ["m1:0", "m5:0"] }),
  item({ id: "p1", seq: 2, kind: "topic", title: "Agent todo list", card_kind: "todo_list", card_keys: ["plan:id:p"] }),
  item({ id: "s1", seq: 3, kind: "task", state: "settled", title: "Cut the branch", card_kind: "todo_list", topic_id: "p1" }),
  item({ id: "q1", seq: 4, state: "waiting", title: "Ship on Friday?", topic_id: "t1", message_id: "m2", card_kind: "qa", card_keys: ["m2:0"] }),
  item({ id: "o1", seq: 5, state: "settled", title: "Which print engine?", card_kind: "operator_question", card_keys: ["m3:0", "m4:0"], message_id: "m4" }),
  item({ id: "c1", seq: 6, kind: "card", state: "settled", title: "Release board", card_kind: "kanban", card_keys: ["m6:0"], message_id: "m6" }),
];

function map(items: MapItem[] = ITEMS): LivingMapData {
  return { scope: "chat", scope_id: "chat-1", title: "Plan the release", items, sources: [] };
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

beforeEach(() => {
  mockRefresh.mockReset();
});

describe("ChatSideCard's Map", () => {
  it("is one Map card where Map and Cards stood, drawn as the vine", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();

    await within(mapCard()).findByRole("list", { name: /6 of 6 items/ });
    expect(screen.queryByRole("region", { name: "Cards" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("region", { name: "Map" })).toHaveLength(1);
    expect(mapCard().querySelectorAll(".vine-node")).toHaveLength(6);
    expect(mockRefresh).toHaveBeenCalledWith("chat", "chat-1");
  });

  it("keeps the Gallery link in the card's header and the cards' count under Sent", async () => {
    mockRefresh.mockResolvedValue(map());
    const { onOpenGallery } = renderCard();

    const sent = await within(mapCard()).findByRole("button", { name: /^Sent/ });
    // Seven cards: the ticket and the agent's question each came twice.
    expect(sent).toHaveTextContent("7");
    fireEvent.click(sent);
    expect(within(mapCard()).getAllByRole("listitem")).toHaveLength(5);
    fireEvent.click(within(mapCard()).getByRole("button", { name: "Gallery" }));
    expect(onOpenGallery).toHaveBeenCalled();
  });

  it("lists a question card once, as the row its question is", async () => {
    mockRefresh.mockResolvedValue(map());
    renderCard();

    await within(mapCard()).findByRole("list", { name: /6 of 6 items/ });
    expect(within(mapCard()).getAllByRole("button", { name: /Ship on Friday\?/ })).toHaveLength(1);
    expect(within(mapCard()).getAllByRole("button", { name: /Which print engine\?/ })).toHaveLength(1);
  });

  it("shows any row in the thread from its details", async () => {
    mockRefresh.mockResolvedValue(map());
    const { onJumpTo } = renderCard();

    fireEvent.click(await within(mapCard()).findByRole("button", { name: /Release board/ }));
    fireEvent.click(within(mapCard()).getByRole("button", { name: "Show in thread" }));
    expect(onJumpTo).toHaveBeenCalledWith("m6");

    fireEvent.click(within(mapCard()).getByRole("button", { name: /Ship on Friday\?/ }));
    fireEvent.click(within(mapCard()).getByRole("button", { name: "Answer in thread" }));
    expect(onJumpTo).toHaveBeenLastCalledWith("m2");
  });

  it("says what would be here before the chat exists, in one message for both old cards", () => {
    renderCard({ sessionId: "" });

    const empty = within(mapCard()).getByText(/Start the conversation/);
    expect(empty).toHaveTextContent(/plans, questions and topics/);
    expect(empty).toHaveTextContent(/tickets, boards and diffs Baxter sends/);
    expect(empty).toHaveTextContent(/Open the gallery/);
    expect(within(mapCard()).getByRole("button", { name: "Gallery" })).toBeInTheDocument();
    expect(mockRefresh).not.toHaveBeenCalled();
  });
});
