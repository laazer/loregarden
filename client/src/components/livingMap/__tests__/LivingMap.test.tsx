import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";

import type { LivingMap as LivingMapData, MapItem } from "../../../api/livingMapApi";
import { LivingMap } from "../LivingMap";

const mockGet = jest.fn();
jest.mock("../../../api/livingMapApi", () => ({
  livingMapApi: { refresh: (...args: unknown[]) => mockGet(...args) },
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
    happened_at: "2026-10-27T10:00:00Z",
    message_id: null,
    card_kind: null,
    card_keys: [],
    ...overrides,
  };
}

const ITEMS: MapItem[] = [
  item({ id: "t1", seq: 1, kind: "topic", title: "Release checklist" }),
  item({ id: "q1", seq: 2, kind: "question", state: "waiting", title: "Ship on Friday?", topic_id: "t1" }),
  item({ id: "k1", seq: 3, kind: "task", state: "settled", title: "Cut the branch", topic_id: "t1" }),
  item({ id: "r1", seq: 4, kind: "change", state: "failed", title: "backend_implementer ran implement" }),
];

function map(items: MapItem[] = ITEMS, sources: LivingMapData["sources"] = []): LivingMapData {
  return { scope: "chat", scope_id: "chat-1", title: "Plan the release", items, sources };
}

function renderMap(onShowInThread?: (messageId: string) => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return render(<LivingMap scope="chat" scopeRef="chat-1" onShowInThread={onShowInThread} />, { wrapper });
}

const rowTitles = () =>
  [...document.querySelectorAll(".living-map-title")].map((node) => node.textContent?.replace(/^.*?: /, ""));

beforeEach(() => {
  mockGet.mockReset();
});

describe("LivingMap", () => {
  it("draws every item on the vine in the order it happened, each named by kind and state", async () => {
    mockGet.mockResolvedValue(map());
    renderMap();

    const list = await screen.findByRole("list", { name: "4 of 4 items, in the order they happened" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    expect(rowTitles()).toEqual(["Release checklist", "Ship on Friday?", "Cut the branch", "backend_implementer ran implement"]);
    expect(screen.getByRole("button", { name: "Question, Waits on you: Ship on Friday?" })).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("chat", "chat-1");
  });

  it("shows one lens at a time, with a count on each", async () => {
    mockGet.mockResolvedValue(map());
    renderMap();

    const waiting = await screen.findByRole("button", { name: /Waiting/ });
    expect(waiting).toHaveTextContent("1");
    fireEvent.click(waiting);

    expect(waiting).toHaveAttribute("aria-pressed", "true");
    expect(rowTitles()).toEqual(["Ship on Friday?"]);
    fireEvent.click(screen.getByRole("button", { name: /Changed/ }));
    expect(rowTitles()).toEqual(["backend_implementer ran implement"]);
  });

  it("focuses a topic: its tendril is drawn, the rest dims, and nothing moves", async () => {
    mockGet.mockResolvedValue(map());
    const { container } = renderMap();
    await screen.findByRole("list");
    const before = rowTitles();

    fireEvent.click(screen.getByRole("button", { name: /^Topic.*Release checklist/ }));

    expect(rowTitles()).toEqual(before);
    expect(container.querySelector(".living-map-tendril path")?.getAttribute("d")).toBeTruthy();
    const rows = [...container.querySelectorAll(".living-map-row")];
    expect(rows.map((row) => row.classList.contains("is-dim"))).toEqual([false, false, false, true]);
    expect(screen.getByRole("button", { name: /Release checklist/, expanded: true })).toBeInTheDocument();
  });

  it("shows a topic chip only where the heading above is a different topic", async () => {
    mockGet.mockResolvedValue(
      map([
        ...ITEMS.slice(0, 3),
        item({ id: "t2", seq: 4, kind: "topic", title: "Launch post" }),
        item({ id: "k2", seq: 5, kind: "task", title: "Tag the release", topic_id: "t1" }),
      ]),
    );
    const { container } = renderMap();
    await screen.findByRole("list");

    const chips = [...container.querySelectorAll(".living-map-row")].map(
      (row) => row.querySelector(".living-map-topic")?.textContent ?? null,
    );
    expect(chips).toEqual([null, null, null, null, "Release checklist"]);

    fireEvent.click(screen.getByRole("button", { name: "Release checklist", pressed: false }));
    expect(screen.getByRole("button", { name: "Release checklist", pressed: true })).toBeInTheDocument();
    expect(container.querySelector(".living-map-tendril path")?.getAttribute("d")).toBeTruthy();
  });

  it("folds back-to-back identical runs into one row that counts them", async () => {
    const run = (id: string, seq: number, state: MapItem["state"], at: string) =>
      item({ id, seq, kind: "change", state, title: "scheduler ran classify", happened_at: at });
    mockGet.mockResolvedValue(
      map([
        run("r1", 1, "failed", "2026-10-27T10:00:00Z"),
        run("r2", 2, "failed", "2026-10-27T10:05:00Z"),
        run("r3", 3, "failed", "2026-10-27T10:10:00Z"),
        run("r4", 4, "settled", "2026-10-27T10:15:00Z"),
      ]),
    );
    renderMap();

    const list = await screen.findByRole("list", { name: "4 of 4 items in 2 rows, in the order they happened" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    const folded = screen.getByRole("button", { name: "Run, Failed, 3 times: scheduler ran classify" });
    expect(list.querySelector(".living-map-times")).toHaveTextContent("×3");

    fireEvent.click(folded);
    expect(screen.getByRole("region", { name: "Details: scheduler ran classify" })).toHaveTextContent("3 times");
  });

  it("opens details just under the clicked row, and Escape hands focus back to it", async () => {
    mockGet.mockResolvedValue(map());
    renderMap();

    const row = await screen.findByRole("button", { name: /Cut the branch/ });
    fireEvent.click(row);
    const detail = screen.getByRole("region", { name: "Details: Cut the branch" });
    expect(detail.style.top).toBe("168px");
    expect(row).toHaveAttribute("aria-controls", detail.id);

    fireEvent.keyDown(detail, { key: "Escape" });
    expect(screen.queryByRole("region", { name: /Details/ })).not.toBeInTheDocument();
    expect(row).toHaveFocus();
    expect(row).toHaveAttribute("aria-expanded", "false");
  });

  it("grows at the tip: a new item leaves every row above it where it was", async () => {
    mockGet.mockResolvedValueOnce(map());
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { container } = render(<LivingMap scope="chat" scopeRef="chat-1" />, { wrapper });
    await screen.findByRole("list");
    const nodes = () =>
      [...container.querySelectorAll<HTMLElement>(".vine-node")].map((node) => [node.dataset.mark, node.className]);
    const before = nodes();

    mockGet.mockResolvedValueOnce(map([...ITEMS, item({ id: "q2", seq: 5, title: "Who announces it?" })]));
    await client.refetchQueries();
    await screen.findByText("Who announces it?");

    const after = nodes();
    expect(after).toHaveLength(5);
    expect(after.slice(0, 4)).toEqual(before);
  });

  it("opens an item's details, and names what a source could not read", async () => {
    mockGet.mockResolvedValue(
      map(
        [item({ id: "a1", kind: "assumption", state: "settled", title: "Assumed UTC", detail: "Assumed UTC everywhere, per the spec." })],
        [{ name: "checkpoints", count: 0, ok: false, error: "No Obsidian vault is configured" }],
      ),
    );
    renderMap();

    const row = await screen.findByRole("button", { name: /Assumed UTC/ });
    fireEvent.click(row);

    expect(row).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Assumed UTC everywhere, per the spec.")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("No Obsidian vault is configured");
  });

  it("says what would be here when it is empty, apart from when it failed", async () => {
    mockGet.mockResolvedValueOnce(map([]));
    const { unmount } = renderMap();
    expect(await screen.findByText(/Nothing on this map yet/)).toBeInTheDocument();
    unmount();

    mockGet.mockRejectedValueOnce(new Error("database is locked"));
    renderMap();
    expect(await screen.findByRole("alert")).toHaveTextContent("This map didn’t load");
    expect(screen.queryByText(/Nothing on this map yet/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("adds a filter past fifty items", async () => {
    const many = Array.from({ length: 60 }, (_, index) =>
      item({ id: `q${index}`, seq: index + 1, title: index === 41 ? "Rotate the keys" : `Question ${index}` }),
    );
    mockGet.mockResolvedValue(map(many));
    renderMap();

    fireEvent.change(await screen.findByRole("textbox", { name: "Filter the map" }), { target: { value: "rotate" } });
    expect(rowTitles()).toEqual(["Rotate the keys"]);
  });
});

/**
 * `.living-map-detail-text` is a bounded `overflow: auto` pane of plain prose
 * (lg-milestone-that-2215). Nothing in it took focus, so the arrow keys had
 * nothing to scroll it from.
 */
describe("the detail pane's keyboard path", () => {
  const WITH_DETAIL = [
    item({
      id: "q1",
      seq: 1,
      kind: "question",
      state: "waiting",
      title: "Ship on Friday?",
      detail: "The release notes are not written and the migration has not been rehearsed.",
    }),
  ];

  it("is a tab stop that steps on to the Close button beside it — AC3", async () => {
    mockGet.mockResolvedValue(map(WITH_DETAIL));
    renderMap();

    fireEvent.click(await screen.findByRole("button", { name: /Ship on Friday\?/ }));
    const pane = screen.getByRole("group", { name: "Detail for Ship on Friday?" });
    expect(pane).toHaveAttribute("tabindex", "0");
    expect(pane).toHaveClass("scroll-focus-ring");

    // `Close` FOLLOWS the pane in DOM order, so the forward Tab is the step
    // that exists here. Asserting a backward one would assert a path the
    // surface does not offer.
    pane.focus();
    expect(pane).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  });

  it("spells out the whole title in the details, which a row clamps to two lines", async () => {
    const long =
      "R3 needs a smoke run's running window observed live, and the window recorded so far closed before the run started";
    mockGet.mockResolvedValue(map([item({ id: "q1", seq: 1, title: long })]));
    renderMap();

    fireEvent.click(await screen.findByRole("button", { name: /R3 needs a smoke run/ }));
    const detail = screen.getByRole("region", { name: `Details: ${long}` });
    expect(within(detail).getByText(long)).toHaveClass("living-map-detail-title");
  });

  it("takes a waiting question to the thread to answer it, and any other item to its card", async () => {
    const onShowInThread = jest.fn();
    mockGet.mockResolvedValue(
      map([
        item({ id: "q1", seq: 1, state: "waiting", title: "Ship on Friday?", message_id: "m-ask" }),
        item({ id: "k1", seq: 2, kind: "task", state: "settled", title: "Cut the branch", message_id: "m-plan" }),
      ]),
    );
    renderMap(onShowInThread);

    fireEvent.click(await screen.findByRole("button", { name: /Ship on Friday\?/ }));
    fireEvent.click(screen.getByRole("button", { name: "Answer in thread" }));
    expect(onShowInThread).toHaveBeenLastCalledWith("m-ask");

    fireEvent.click(screen.getByRole("button", { name: /Cut the branch/ }));
    fireEvent.click(screen.getByRole("button", { name: "Show in thread" }));
    expect(onShowInThread).toHaveBeenLastCalledWith("m-plan");
  });

  it("unmounts cleanly with details open where scrollIntoView returns a promise, as Chrome's does", async () => {
    const scroll = jest.fn(() => Promise.resolve());
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { value: scroll, configurable: true });
    try {
      mockGet.mockResolvedValue(map([item({ id: "q1", seq: 1, title: "Ship on Friday?", message_id: "m-ask" })]));
      const { unmount } = renderMap(jest.fn());

      fireEvent.click(await screen.findByRole("button", { name: /Ship on Friday\?/ }));
      expect(scroll).toHaveBeenCalledWith({ block: "nearest" });
      expect(() => unmount()).not.toThrow();
    } finally {
      delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("offers no way to the thread for an item with no message, or a map with no thread", async () => {
    mockGet.mockResolvedValue(map([item({ id: "r1", seq: 1, kind: "change", title: "spec ran spec" })]));
    renderMap(jest.fn());

    fireEvent.click(await screen.findByRole("button", { name: /spec ran spec/ }));
    expect(screen.queryByRole("button", { name: /in thread/ })).toBeNull();
  });

  it("renders no labelled pane when the item carries no detail — AC8", async () => {
    mockGet.mockResolvedValue(map([item({ id: "q1", seq: 1, title: "Ship on Friday?", detail: "" })]));
    renderMap();

    fireEvent.click(await screen.findByRole("button", { name: /Ship on Friday\?/ }));
    // No detail means no pane at all, rather than a box announcing a name with
    // nothing behind it. The `dl` above it still says what the item is.
    expect(screen.queryByRole("group", { name: "Detail for Ship on Friday?" })).toBeNull();
    expect(screen.getByRole("region", { name: "Details: Ship on Friday?" })).toBeInTheDocument();
  });
  describe("the cards a chat sent", () => {
    // A thread whose turns sent a ticket card twice, a board, a question card
    // and a plan: each card belongs to the row the map already has for it.
    const SENT: MapItem[] = [
      item({ id: "t1", seq: 1, kind: "topic", title: "Print engine", card_kind: "ticket", card_keys: ["m1:0", "m4:0"], message_id: "m4" }),
      item({ id: "b1", seq: 2, kind: "card", state: "settled", title: "Release board", card_kind: "kanban", card_keys: ["m1:1"], message_id: "m1" }),
      item({ id: "q1", seq: 3, kind: "question", state: "waiting", title: "Land it today?", card_kind: "qa", card_keys: ["m2:0"], message_id: "m2" }),
      item({ id: "p1", seq: 4, kind: "topic", title: "Ship it", card_kind: "todo_list", card_keys: ["plan:id:ship"], message_id: "m3" }),
      item({ id: "s1", seq: 5, kind: "task", state: "settled", title: "Cut the branch", topic_id: "p1", card_kind: "todo_list", message_id: "m3" }),
    ];

    it("renders a question card as its one row, marked with the card it came in", async () => {
      mockGet.mockResolvedValue(map(SENT));
      renderMap(jest.fn());

      await screen.findByRole("list", { name: /5 of 5 items/ });
      const rows = screen.getAllByRole("button", { name: /Land it today\?/ });
      expect(rows).toHaveLength(1);
      expect(rows[0]).toHaveAccessibleName("Question, Waits on you, sent as Question: Land it today?");
      expect(rows[0].querySelector("[data-card-mark]")).toHaveAttribute("data-card-mark", "card");
      expect(rowTitles().filter((title) => title === "Land it today?")).toHaveLength(1);
    });

    it("marks each card's kind beside its state mark, and only on rows that carry one", async () => {
      mockGet.mockResolvedValue(map(SENT));
      renderMap();

      await screen.findByRole("list", { name: /5 of 5 items/ });
      const marks = [...document.querySelectorAll(".living-map-row")].map(
        (row) => row.querySelector("[data-card-mark]")?.getAttribute("data-card-mark") ?? null,
      );
      // A plan's steps are the plan's rows, not cards of their own.
      expect(marks).toEqual(["ticket", "board", "card", "plan", null]);
    });

    it("filters to the rows that carry a card under Sent, which counts the cards sent", async () => {
      mockGet.mockResolvedValue(map(SENT));
      renderMap();

      const sent = await screen.findByRole("button", { name: /^Sent/ });
      // Five cards: the ticket card was sent twice, on one row.
      expect(sent).toHaveTextContent("5");
      fireEvent.click(sent);

      expect(sent).toHaveAttribute("aria-pressed", "true");
      expect(rowTitles()).toEqual(["Print engine", "Release board", "Land it today?", "Ship it"]);
      fireEvent.click(screen.getByRole("button", { name: /^Topic.*Print engine/ }));
      expect(screen.getByRole("region", { name: "Details: Print engine" })).toHaveTextContent("sent as Ticket, 2 times");
    });

    it("offers no Sent lens on a ticket's map, which sends no cards", async () => {
      mockGet.mockResolvedValue({ ...map(), scope: "ticket" });
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(
        <QueryClientProvider client={client}>
          <LivingMap scope="ticket" scopeRef="t-1" />
        </QueryClientProvider>,
      );

      await screen.findByRole("button", { name: /^Changed/ });
      expect(screen.queryByRole("button", { name: /^Sent/ })).toBeNull();
    });

    it("still draws a settled item as a leaf, carrying a card or not", async () => {
      mockGet.mockResolvedValue(map(SENT));
      renderMap();

      await screen.findByRole("list", { name: /5 of 5 items/ });
      const mark = (title: string) =>
        screen.getByRole("button", { name: new RegExp(title) }).closest("li")?.querySelector(".vine-node")?.getAttribute("data-mark");
      expect(mark("Release board")).toBe("leaf");
      expect(mark("Cut the branch")).toBe("leaf");
      expect(mark("Land it today")).toBe("bud-held");
      expect(mark("Ship it")).toBe("fork");
    });
  });
});
