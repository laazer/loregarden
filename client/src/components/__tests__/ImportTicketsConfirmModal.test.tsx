/**
 * The import confirm surface at the volume the acceptance criteria name.
 *
 * Criteria covered here: UI-PURPOSE, UI-ACTION, UI-VOLUME, UI-ATTENTION,
 * UI-EDGES-BOUNDS, UI-RESULT, UI-STATE-LOADING-EMPTY, UI-STATE-ERROR-INFLIGHT
 * and the focus half of UI-KEYBOARD-MOTION. The picker's own loading footer
 * and the flow's navigation live in `dashboard/__tests__/ImportTicketsFlow`.
 *
 * Volume is the real corpus's: 56 source files, 82 dependency lines (40
 * in-batch across 21 distinct TC targets, 42 naming 19 markers outside the
 * workspace, 7 files declaring none, at most 4 on one file), against a
 * workspace holding 77 tickets and 7 milestones.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ImportTicketsConfirmModal } from "../ImportTicketsConfirmModal";

const mockApi = { tickets: jest.fn() };
jest.mock("../../api/client", () => {
  const actual = jest.requireActual("../../api/client");
  return { ...actual, get api() { return mockApi; } };
});

const mockPushToast = jest.fn();
jest.mock("../../state/toastStore", () => ({
  ...jest.requireActual("../../state/toastStore"),
  pushToast: (...args: unknown[]) => mockPushToast(...args),
  toastError: (...args: unknown[]) => mockPushToast(...args),
}));

/**
 * The result step and `Back to files` are new props (R9, R12). Widened here so
 * these tests describe rendered behaviour rather than wait on a prop signature;
 * drop the cast once the component declares them.
 */
const Confirm = ImportTicketsConfirmModal as unknown as (
  props: Record<string, unknown>,
) => ReturnType<typeof ImportTicketsConfirmModal>;

/** A workspace of the size UI-VOLUME measures: 77 tickets, 7 milestones. */
function workspaceTickets() {
  const milestones = Array.from({ length: 7 }, (_, n) => ({
    id: `ms-${n}`,
    external_id: `lor-m-${n}`,
    title: `Milestone ${n}`,
    work_item_type: "milestone",
    milestone: `m-${n}`,
  }));
  const rest = Array.from({ length: 70 }, (_, n) => ({
    id: `cap-${n}`,
    external_id: `lor-c-${n}`,
    title: `Capability ${n}`,
    work_item_type: "capability",
    milestone: "m-0",
  }));
  return [...milestones, ...rest];
}

interface ItemOverrides {
  title?: string;
  parent?: boolean;
  deps?: Array<{ ref: string; label: string; resolution: string }>;
}

function item(name: string, overrides: ItemOverrides = {}) {
  const { title = name.replace(/\.md$/, ""), parent = true, deps = [] } = overrides;
  return {
    title,
    work_item_type: "task",
    description: "## Context\n\nBody.",
    acceptance_criteria: ["It works"],
    priority: 3,
    milestone: "",
    external_id: name.split("-").slice(0, 2).join("-"),
    parent_external_id: parent ? "lor-c-0" : "",
    parent_ticket_id: null,
    source_format: "md",
    source_label: name,
    source_path: `/repo/backlog/${name}`,
    source_relative_path: name,
    depends_on: deps,
  };
}

/** `count` file-shaped items, named so filename order is NOT insertion order. */
function batch(count: number, overrides: (index: number) => ItemOverrides = () => ({})) {
  return Array.from({ length: count }, (_, n) => {
    const index = count - n; // deliberately descending by name
    return item(`TC-${String(index).padStart(2, "0")}.1-item.md`, overrides(n));
  });
}

function preview(tickets: ReturnType<typeof batch>, extra: Record<string, unknown> = {}) {
  const deps = tickets.flatMap((t) => t.depends_on);
  return {
    tickets,
    errors: [],
    warnings: [],
    total: tickets.length,
    by_type: { task: tickets.length },
    formats: ["md"],
    show_preview: true,
    dependency_line_count: deps.length,
    edge_count: deps.filter((d) => d.resolution !== "outside_workspace").length,
    outside_workspace_count: deps.filter((d) => d.resolution === "outside_workspace").length,
    ...extra,
  };
}

function renderConfirm(props: Record<string, unknown> = {}) {
  const onClose = jest.fn();
  const onConfirm = jest.fn();
  const onBackToFiles = jest.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <Confirm
        open
        workspaceSlug="loregarden"
        preview={preview(batch(3))}
        isImporting={false}
        partial={null}
        result={null}
        onClose={onClose}
        onConfirm={onConfirm}
        onBackToFiles={onBackToFiles}
        {...props}
      />
    </QueryClientProvider>,
  );
  return { ...view, onClose, onConfirm, onBackToFiles };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.tickets.mockResolvedValue(workspaceTickets());
});

// ---------------------------------------------------------------------------
// UI-PURPOSE — the one question the surface answers
// ---------------------------------------------------------------------------

describe("UI-PURPOSE — the Summary states the whole batch", () => {
  const CORPUS = preview(
    batch(56, (n) => ({
      deps:
        n < 40
          ? [{ ref: `TC-${n}.9`, label: "in batch", resolution: "in_batch" }]
          : n < 49
            ? [{ ref: "muse Sprint 10", label: "marketing", resolution: "outside_workspace" }]
            : [],
    })),
    { dependency_line_count: 82, edge_count: 40, outside_workspace_count: 42 },
  );

  it("says how many work items, how many lines become edges, and how many do not", async () => {
    renderConfirm({ preview: CORPUS });
    const summary = screen.getByText("Summary").parentElement as HTMLElement;
    await waitFor(() => expect(summary).toHaveTextContent("56"));
    expect(summary).toHaveTextContent("82");
    expect(summary).toHaveTextContent("40");
    expect(summary).toHaveTextContent("42");
  });

  it("takes all three figures from the server rather than counting the drafts", async () => {
    // D1. The counts the operator reads must be the ones the import will act
    // on; a client that recounted `preview.tickets` would disagree with the
    // server the moment either resolver changed.
    renderConfirm({
      preview: preview(batch(2), {
        dependency_line_count: 82,
        edge_count: 40,
        outside_workspace_count: 42,
      }),
    });
    const summary = screen.getByText("Summary").parentElement as HTMLElement;
    await waitFor(() => expect(summary).toHaveTextContent("40"));
    expect(summary).toHaveTextContent("42");
  });

  it("states a zero rather than omitting the figure when nothing resolves", async () => {
    renderConfirm({ preview: preview(batch(3)) });
    const summary = screen.getByText("Summary").parentElement as HTMLElement;
    await waitFor(() => expect(summary).toHaveTextContent("3"));
    expect(summary.textContent).not.toMatch(/undefined|NaN/);
    expect(summary).toHaveTextContent("0");
  });
});

// ---------------------------------------------------------------------------
// UI-ACTION / UI-ATTENTION — the filter beside the stack
// ---------------------------------------------------------------------------

describe("UI-ACTION — the Needs attention / All filter", () => {
  /** Four items that cannot import as read: two untitled, two parentless. */
  const fourBad = (count: number) =>
    preview(batch(count, (n) => ({ title: n < 2 ? "" : undefined, parent: !(n >= 2 && n < 4) })));

  /**
   * The corpus's own size, for the two assertions whose wording names it. The
   * rest use a batch just over the collapse threshold: they are about the
   * filter's behaviour, which does not change between 13 items and 56, and a
   * 56-card mount per test costs more wall-clock than it buys.
   */
  const WITH_FOUR_BAD_56 = fourBad(56);
  const WITH_FOUR_BAD_13 = fourBad(13);

  it("states its count the way the criterion spells it", async () => {
    renderConfirm({ preview: WITH_FOUR_BAD_56 });
    expect(await screen.findByText(/Needs attention · 4 of 56/)).toBeInTheDocument();
  });

  it("narrows the stack to exactly the items that will not import as read", async () => {
    renderConfirm({ preview: WITH_FOUR_BAD_56 });
    await screen.findByText(/Needs attention · 4 of 56/);
    expect(screen.getAllByRole("article")).toHaveLength(4);
  });

  it("shows every item again under All", async () => {
    renderConfirm({ preview: WITH_FOUR_BAD_13 });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(13));
  });

  it("reads the same predicate as the Import blockers, not a second copy", async () => {
    // X5. `validateImportDraft` is the one "cannot import as read" answer. A
    // copy inside the card fails silently, with the filter's count disagreeing
    // with the blocker list's length.
    renderConfirm({ preview: WITH_FOUR_BAD_13 });
    await screen.findByText(/Needs attention · 4 of 13/);
    const blockers = screen.getByText("Import blockers").parentElement as HTMLElement;
    expect(within(blockers).getAllByRole("listitem")).toHaveLength(4);
  });

  it("follows an edit: fixing an item drops it out of the filtered set", async () => {
    renderConfirm({ preview: WITH_FOUR_BAD_13 });
    await screen.findByText(/Needs attention · 4 of 13/);
    /* The one untitled card, not whichever card is first: the stack is ordered
       by source filename, so position 0 is a card missing its PARENT, and
       typing a title into that one fixes nothing — the count would stay at 4
       and the assertion below would be read as a defect in the filter. */
    const untitled = screen
      .getAllByPlaceholderText("Work item title")
      .find((input) => (input as HTMLInputElement).value === "");
    await userEvent.type(untitled as HTMLElement, "T");
    expect(await screen.findByText(/Needs attention · 3 of 13/)).toBeInTheDocument();
  });

  it("offers the filter even when nothing needs attention, stating zero", async () => {
    // An absent control reads as "this surface has no filter", and the
    // operator cannot tell a clean batch from a missing feature.
    renderConfirm({ preview: preview(batch(13)) });
    expect(await screen.findByText(/Needs attention · 0 of 13/)).toBeInTheDocument();
    expect(screen.getAllByRole("article").length).toBeGreaterThan(0);
  });
});

describe("UI-ATTENTION — attention is the default over 12 items", () => {
  it("opens on Needs attention when the batch is over 12", async () => {
    renderConfirm({ preview: preview(batch(13, (n) => ({ parent: n !== 0 }))) });
    const attention = await screen.findByRole("button", { name: /Needs attention/ });
    expect(attention).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
  });

  it("opens on All at 12 or fewer", async () => {
    renderConfirm({ preview: preview(batch(12, (n) => ({ parent: n !== 0 }))) });
    const all = await screen.findByRole("button", { name: /^All/ });
    expect(all).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(12));
  });

  it("renders a card that cannot import as read expanded, whatever the collapse rule says", async () => {
    // 13 items collapses the stack; the one bad card must still be open, or
    // the operator has to hunt for the field they are being asked to fix.
    renderConfirm({ preview: preview(batch(13, (n) => ({ parent: n !== 0 }))) });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const headers = await screen.findAllByRole("button", { expanded: false });
    expect(headers).toHaveLength(12);
    expect(screen.getAllByRole("button", { expanded: true })).toHaveLength(1);
  });
});

// ---------------------------------------------------------------------------
// UI-VOLUME — the collapse rule
// ---------------------------------------------------------------------------

describe("UI-VOLUME — past 12 cards the stack collapses", () => {
  const thirteen = () => preview(batch(13));
  const twelve = () => preview(batch(12));

  it("collapses at 13 and not at 12 — both sides of the threshold", async () => {
    const { unmount } = renderConfirm({ preview: twelve() });
    await screen.findAllByRole("article");
    expect(screen.queryAllByRole("button", { expanded: false })).toHaveLength(0);
    unmount();

    renderConfirm({ preview: thirteen() });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    await waitFor(() =>
      expect(screen.getAllByRole("button", { expanded: false })).toHaveLength(13),
    );
  });

  it("uses the shared REPEATED threshold rather than a re-declared 12", async () => {
    // R12. Two copies of one number drift; this pins the import of the shared
    // constant by asserting the module still says 12.
    // Read loosely on purpose: the constant is not exported yet, and a typed
    // import would fail the type check rather than this assertion.
    const usability: Record<string, unknown> = await import("../../lib/usabilityCheck");
    expect(usability.REPEATED).toBe(12);
  });

  it("draws a collapsed card as one row: index, source filename, title, type, a chip per state", async () => {
    renderConfirm({
      preview: preview(
        batch(13, () => ({
          deps: [
            { ref: "TC-9.1", label: "a", resolution: "in_batch" },
            { ref: "adam Sprint 1", label: "b", resolution: "outside_workspace" },
          ],
        })),
      ),
    });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const header = (await screen.findAllByRole("button", { expanded: false }))[0];
    expect(header).toHaveTextContent("1");
    expect(header).toHaveTextContent("TC-01.1-item.md");
    expect(header).toHaveTextContent("TC-01.1-item");
    expect(header).toHaveTextContent("Task");
    expect(within(header).getAllByText(/In this batch|Outside this workspace/)).toHaveLength(2);
  });

  it("chips a dependency STATE once, not a chip per line", async () => {
    // Four lines in the same state on one file (the corpus's busiest) must not
    // become four identical chips in a one-row summary.
    renderConfirm({
      preview: preview(
        batch(13, () => ({
          deps: Array.from({ length: 4 }, (_, n) => ({
            ref: `TC-9.${n}`,
            label: "x",
            resolution: "in_batch",
          })),
        })),
      ),
    });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const header = (await screen.findAllByRole("button", { expanded: false }))[0];
    expect(within(header).getAllByText("In this batch")).toHaveLength(1);
  });

  it("expands a collapsed card in place when its header is pressed", async () => {
    renderConfirm({ preview: thirteen() });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const header = (await screen.findAllByRole("button", { expanded: false }))[0];
    await userEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByPlaceholderText("Work item title").length).toBeGreaterThan(0);
  });

  it("expands only the card whose header was pressed", async () => {
    renderConfirm({ preview: thirteen() });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const headers = await screen.findAllByRole("button", { expanded: false });
    await userEvent.click(headers[4]);
    expect(screen.getAllByRole("button", { expanded: true })).toHaveLength(1);
    expect(screen.getAllByRole("button", { expanded: false })).toHaveLength(12);
  });

  it("orders the stack by source filename ascending, not by arrival", async () => {
    // The fixture arrives descending by name on purpose: a stack that rendered
    // `preview.tickets` in order would pass a length check and still be wrong.
    renderConfirm({ preview: thirteen() });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const headers = await screen.findAllByRole("button", { expanded: false });
    const names = headers.map(
      (h) => h.textContent?.match(/TC-\d+\.\d+-item\.md/)?.[0] ?? "",
    );
    expect(names).toEqual([...names].sort());
  });

  it("never reorders as items are edited", async () => {
    renderConfirm({ preview: preview(batch(13)) });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const before = (await screen.findAllByRole("button", { expanded: false })).map(
      (h) => h.textContent?.match(/TC-\d+\.\d+-item\.md/)?.[0] ?? "",
    );
    const header = (await screen.findAllByRole("button", { expanded: false }))[3];
    await userEvent.click(header);
    await userEvent.type(screen.getAllByPlaceholderText("Work item title")[0], "zzz");
    const after = screen
      .getAllByRole("button", { expanded: false })
      .map((h) => h.textContent?.match(/TC-\d+\.\d+-item\.md/)?.[0] ?? "");
    expect(after).toEqual(before.filter((name) => name !== before[3]));
  });

  it("puts the Import button one Tab from the filter, past no card fields", async () => {
    // 56 cards × ~6 fields is 300-odd stops between the filter and the action.
    renderConfirm({ preview: preview(batch(13)) });
    const attention = await screen.findByRole("button", { name: /Needs attention/ });
    attention.focus();
    await userEvent.tab();
    await userEvent.tab();
    const reached = document.activeElement as HTMLElement;
    const importButton = screen.getByRole("button", { name: /^Import \d+ items?$/ });
    expect([importButton, screen.getByRole("button", { name: /^All/ })]).toContain(reached);
    expect(reached.closest("article")).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// UI-EDGES-BOUNDS — an outside line never blocks
// ---------------------------------------------------------------------------

describe("UI-EDGES-BOUNDS — `Outside this workspace` is not a blocker", () => {
  it("leaves Import pressable when every line names something foreign", async () => {
    renderConfirm({
      preview: preview(
        batch(3, () => ({
          deps: [{ ref: "adam Sprint 1", label: "user model", resolution: "outside_workspace" }],
        })),
      ),
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /^Import 3 items$/ })).toBeEnabled(),
    );
    expect(screen.queryByText("Import blockers")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// UI-RESULT — the result step
// ---------------------------------------------------------------------------

const RESULT = {
  created_count: 56,
  ticket_ids: Array.from({ length: 56 }, (_, n) => `t-${n}`),
  errors: [],
  edges_created: 40,
  unresolved_refs: ["TC-1.1-card-model.md → adam Sprint 1"],
  source_files: [
    {
      source_path: "/repo/backlog/TC-1.1-card-model.md",
      source_relative_path: "TC-1.1-card-model.md",
      ticket_ids: ["t-0"],
      external_ids: ["lor-c-900"],
      edges_created: 0,
      unresolved_refs: ["TC-1.1-card-model.md → adam Sprint 1"],
      complete: true,
      incomplete_reason: "",
    },
    {
      source_path: "/repo/backlog/TC-1.2-card-template-model.md",
      source_relative_path: "TC-1.2-card-template-model.md",
      ticket_ids: [],
      external_ids: [],
      edges_created: 0,
      unresolved_refs: [],
      complete: false,
      incomplete_reason: "Its work item was not created: 13 acceptance criteria; the cap is 12.",
    },
  ],
};

describe("UI-RESULT — what the import left behind", () => {
  it("heads the step with how many work items were imported", async () => {
    renderConfirm({ result: RESULT });
    expect(await screen.findByText("Imported 56 work items")).toBeInTheDocument();
  });

  it("lists the edges created and the lines that produced none", async () => {
    renderConfirm({ result: RESULT });
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("40");
    expect(dialog).toHaveTextContent("TC-1.1-card-model.md → adam Sprint 1");
  });

  it("accounts for every source file under `Source files now in loregarden`", async () => {
    renderConfirm({ result: RESULT });
    const section = (await screen.findByText("Source files now in loregarden"))
      .parentElement as HTMLElement;
    expect(section).toHaveTextContent("TC-1.1-card-model.md");
    expect(section).toHaveTextContent("TC-1.2-card-template-model.md");
  });

  it("separates fully represented files from incomplete ones, with the reason", async () => {
    // "What can I delete?" is the question; a flat list of 56 filenames with no
    // complete/incomplete split answers it wrongly and irreversibly.
    renderConfirm({ result: RESULT });
    const section = (await screen.findByText("Source files now in loregarden"))
      .parentElement as HTMLElement;
    const complete = within(section).getByText("TC-1.1-card-model.md").closest("li, tr, div");
    const incomplete = within(section)
      .getByText("TC-1.2-card-template-model.md")
      .closest("li, tr, div");
    expect(complete?.parentElement).not.toBe(incomplete?.parentElement);
    expect(section).toHaveTextContent(
      "Its work item was not created: 13 acceptance criteria; the cap is 12.",
    );
  });

  it("names what now represents a complete file", async () => {
    renderConfirm({ result: RESULT });
    const section = (await screen.findByText("Source files now in loregarden"))
      .parentElement as HTMLElement;
    expect(section).toHaveTextContent("lor-c-900");
  });

  it("footers `Open <first external id>` beside Close, and lands focus on it", async () => {
    renderConfirm({ result: RESULT });
    const open = await screen.findByRole("button", { name: "Open lor-c-900" });
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
    await waitFor(() => expect(open).toHaveFocus());
  });

  it("offers no Import button on the result step", async () => {
    // The action is spent; a second press would import the batch twice.
    renderConfirm({ result: RESULT });
    await screen.findByText("Imported 56 work items");
    expect(screen.queryByRole("button", { name: /^Import \d/ })).not.toBeInTheDocument();
  });

  it("keeps the partial step's shape and gives it the same section", async () => {
    renderConfirm({
      partial: { created: 1, total: 2, errors: ["b.md: could not resolve parent work item"] },
      result: { ...RESULT, created_count: 1, errors: ["b.md: could not resolve parent work item"] },
    });
    const dialog = await screen.findByRole("dialog", {
      name: "Some work items were not imported",
    });
    expect(dialog).toHaveTextContent("1 of 2 created");
    expect(within(dialog).getByText("Source files now in loregarden")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// UI-STATE-LOADING-EMPTY
// ---------------------------------------------------------------------------

describe("UI-STATE-LOADING-EMPTY", () => {
  it("carries no skeleton: the step does not open until the preview has arrived", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={client}>
        <Confirm
          open
          workspaceSlug="loregarden"
          preview={null}
          isImporting={false}
          partial={null}
          result={null}
          onClose={() => {}}
          onConfirm={() => {}}
          onBackToFiles={() => {}}
        />
      </QueryClientProvider>,
    );
    expect(container.querySelector(".skeleton")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("disables every milestone and parent Select while the workspace's tickets load", async () => {
    let settle: (value: unknown) => void = () => {};
    mockApi.tickets.mockReturnValue(new Promise((resolve) => { settle = resolve; }));
    renderConfirm({ preview: preview(batch(2)) });

    const selects = await screen.findAllByRole("combobox");
    expect(selects.length).toBeGreaterThan(0);
    for (const select of selects) expect(select).toBeDisabled();
    expect(screen.getAllByText("Loading milestones…").length).toBeGreaterThan(0);

    settle(workspaceTickets());
    await waitFor(() => expect(screen.getAllByRole("combobox")[0]).toBeEnabled());
  });

  it("says verbatim what an empty batch means and how to fix it", async () => {
    renderConfirm({ preview: preview([], { total: 0, by_type: {}, formats: [] }), fileCount: 3 });
    expect(
      await screen.findByText(
        'No work items were found in the 3 files you chose. A markdown file needs a top-level heading for its title, and dependency lines under a "## Dependencies" heading.',
      ),
    ).toBeInTheDocument();
  });

  it("disables Import and offers Back to files on the empty state", async () => {
    const { onBackToFiles } = renderConfirm({
      preview: preview([], { total: 0, by_type: {}, formats: [] }),
      fileCount: 3,
    });
    expect(screen.getByRole("button", { name: /^Import/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Back to files" }));
    expect(onBackToFiles).toHaveBeenCalledTimes(1);
  });

  it("offers Back to files on a non-empty batch too, so the step is never a dead end", async () => {
    const { onBackToFiles } = renderConfirm({ preview: preview(batch(3)) });
    await userEvent.click(await screen.findByRole("button", { name: "Back to files" }));
    expect(onBackToFiles).toHaveBeenCalledTimes(1);
  });
});

// ---------------------------------------------------------------------------
// UI-STATE-ERROR-INFLIGHT
// ---------------------------------------------------------------------------

describe("UI-STATE-ERROR-INFLIGHT", () => {
  it("renders the failure inline above the footer, in the words the criterion fixes", async () => {
    renderConfirm({
      preview: preview(batch(3)),
      importError: "the database is being migrated",
    });
    expect(
      await screen.findByText(
        "Could not import: the database is being migrated. Your edits are still here — fix the item it names and press Import again.",
      ),
    ).toBeInTheDocument();
  });

  it("keeps every draft edit, Import pressable and Close live after a failure", async () => {
    const { onClose, rerender } = renderConfirm({ preview: preview(batch(3)) });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await userEvent.type(screen.getAllByPlaceholderText("Work item title")[0], " edited");

    rerender(
      <QueryClientProvider client={client}>
        <Confirm
          open
          workspaceSlug="loregarden"
          preview={preview(batch(3))}
          isImporting={false}
          partial={null}
          result={null}
          importError="the database is being migrated"
          onClose={onClose}
          onConfirm={() => {}}
          onBackToFiles={() => {}}
        />
      </QueryClientProvider>,
    );

    expect(
      (screen.getAllByPlaceholderText("Work item title")[0] as HTMLInputElement).value,
    ).toContain("edited");
    expect(screen.getByRole("button", { name: /^Import 3 items$/ })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("reads `Importing <n> items…` and disables the primary while in flight", async () => {
    renderConfirm({ preview: preview(batch(3)), isImporting: true });
    const primary = await screen.findByRole("button", { name: "Importing 3 items…" });
    expect(primary).toBeDisabled();
  });

  it("makes nothing on the surface interactive while in flight", async () => {
    // A half-written batch cannot be undone from here, so there is no control
    // that could usefully be pressed.
    renderConfirm({ preview: preview(batch(3)), isImporting: true });
    await waitFor(() => expect(screen.getAllByRole("button").length).toBeGreaterThan(0));
    for (const control of [
      ...screen.getAllByRole("button"),
      ...screen.queryAllByRole("combobox"),
      ...screen.queryAllByRole("textbox"),
    ]) {
      expect(control).toBeDisabled();
    }
  });

  it("ignores Escape and the backdrop while in flight", async () => {
    const { onClose, container } = renderConfirm({
      preview: preview(batch(3)),
      isImporting: true,
    });
    await userEvent.keyboard("{Escape}");
    const backdrop = container.querySelector(".modal-backdrop, [data-modal-backdrop]");
    if (backdrop) await userEvent.click(backdrop);
    expect(onClose).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// UI-KEYBOARD-MOTION — focus, and the one piece of motion
// ---------------------------------------------------------------------------

describe("UI-KEYBOARD-MOTION", () => {
  it("lands focus on the filter control when the confirm step opens", async () => {
    renderConfirm({ preview: preview(batch(13)) });
    const attention = await screen.findByRole("button", { name: /Needs attention/ });
    await waitFor(() => expect(attention).toHaveFocus());
  });

  it("closes on Escape when it is not importing", async () => {
    const { onClose } = renderConfirm({ preview: preview(batch(3)) });
    await screen.findByRole("dialog");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it("animates only the disclosure arrow, never a card's height", async () => {
    renderConfirm({ preview: preview(batch(13)) });
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    const header = (await screen.findAllByRole("button", { expanded: false }))[0];
    const article = header.closest("article") as HTMLElement;
    expect(article.style.transition).not.toMatch(/height|max-height/);
    expect(header.querySelector("[class*=disclosure], [class*=arrow], [class*=caret]")).not.toBeNull();
  });
});

// ---------------------------------------------------------------------------
// The batch-level parent, and the states it leaves behind
//
// Measured on the real corpus against a snapshot of tinkercg: the workspace
// holds no capability, so every one of the 56 cards reads `No Capability
// available`, all 56 fail `importDraftIssues`, and the first view is 56
// expanded cards under a 56-line `Import blockers` list with Import disabled.
// R7's `TicketImportRequest.parent_external_id` is what makes that escapable,
// and these pin that it is sent as a default rather than written into the
// items — and that the filter it empties says so instead of rendering nothing.
// ---------------------------------------------------------------------------

describe("the batch parent — escaping a batch where nothing names a parent", () => {
  const parentless = (count: number) => preview(batch(count, () => ({ parent: false })));

  /** A workspace with milestones only: nothing in it can parent a task. */
  function withoutCapabilities() {
    mockApi.tickets.mockResolvedValue(
      workspaceTickets().filter((ticket) => ticket.work_item_type === "milestone"),
    );
  }

  /** The batch defaults row, so a `+ Capability` here is not a card's own. */
  async function batchParentRow() {
    const field = await screen.findByLabelText("Parent for items with none");
    // The workspace's own tickets arrive async, and every Select reads
    // `Loading…` and stays disabled until they do (UI-STATE-LOADING-EMPTY).
    await waitFor(() => expect(field).toBeEnabled());
    return { field: field as HTMLSelectElement, row: field.closest(".modal-field") as HTMLElement };
  }

  const chooseBatchParent = async (value: string) => {
    const { field } = await batchParentRow();
    await userEvent.selectOptions(field, value);
  };

  it("folds 56 copies of one blocker into a row that names the count", async () => {
    // REPEATED. 56 rows of the same sentence is a wall, and the wall hides
    // that one selection answers every one of them.
    renderConfirm({ preview: parentless(56) });
    const blockers = (await screen.findByText("Import blockers")).parentElement as HTMLElement;
    const rows = within(blockers).getAllByRole("listitem");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("56 items");
    expect(rows[0]).toHaveTextContent("assign a parent work item before importing");
  });

  it("names each blocker in full while they still fit", async () => {
    renderConfirm({ preview: parentless(4) });
    const blockers = (await screen.findByText("Import blockers")).parentElement as HTMLElement;
    expect(within(blockers).getAllByRole("listitem")).toHaveLength(4);
  });

  it("clears every blocker with one selection", async () => {
    /* Just over the collapse threshold, per this file's own convention: a
       selection re-renders every card, and a 56-card mount re-rendered twice
       exceeds the 20s test budget on a loaded box without changing what is
       being claimed. The 56-wide claims are the two whose wording names 56. */
    renderConfirm({ preview: parentless(13) });
    await screen.findByText(/Needs attention · 13 of 13/);
    await chooseBatchParent("lor-c-0");
    await waitFor(() => expect(screen.queryByText("Import blockers")).not.toBeInTheDocument());
    expect(await screen.findByRole("button", { name: /^Import 13 items/ })).toBeEnabled();
  });

  it("sends it with the import instead of writing it into the items", async () => {
    // R7 is a default, never an override: the items go up exactly as the
    // operator left them, and the server applies the default only where one
    // names no parent. A client that stamped all 56 would also overwrite the
    // parents an operator had already chosen on individual cards.
    const { onConfirm } = renderConfirm({ preview: parentless(13) });
    await chooseBatchParent("lor-c-0");
    await userEvent.click(await screen.findByRole("button", { name: /^Import 13 items/ }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    const [tickets, parentExternalId] = onConfirm.mock.calls[0];
    expect(parentExternalId).toBe("lor-c-0");
    expect(tickets).toHaveLength(13);
    expect(tickets.every((ticket: { parent_external_id: string }) => !ticket.parent_external_id)).toBe(true);
  });

  it("leaves a card that names its own parent alone", async () => {
    const mixed = preview(batch(13, (n) => ({ parent: n === 0 })));
    const { onConfirm } = renderConfirm({ preview: mixed });
    await chooseBatchParent("lor-c-0");
    await userEvent.click(await screen.findByRole("button", { name: /^Import 13 items/ }));
    const [tickets] = onConfirm.mock.calls[0];
    const named = tickets.filter((ticket: { parent_external_id: string }) => ticket.parent_external_id);
    expect(named).toHaveLength(1);
    expect(named[0].parent_external_id).toBe("lor-c-0");
  });

  it("states how many items the default will answer for", async () => {
    renderConfirm({ preview: parentless(56) });
    expect(await screen.findByText(/56 items carry no parent/)).toBeInTheDocument();
  });

  it("offers a way to create one when the workspace holds nothing that can be their parent", async () => {
    // The corpus's own case: tinkercg has no capability at all, so a select
    // over existing containers can only read "none available" — the state the
    // real-surface run got stuck in.
    withoutCapabilities();
    renderConfirm({ preview: parentless(13) });
    const { field, row } = await batchParentRow();
    expect(field).toHaveDisplayValue("Nothing here can be their parent yet — create one");
    expect(within(row).getByRole("button", { name: "+ Capability" })).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "+ Feature" })).toBeInTheDocument();
  });

  it("adopts a capability created from that row as the batch default", async () => {
    withoutCapabilities();
    renderConfirm({ preview: parentless(13) });
    await screen.findByText(/Needs attention · 13 of 13/);
    const { row } = await batchParentRow();

    await userEvent.click(within(row).getByRole("button", { name: "+ Feature" }));
    await userEvent.type(within(row).getByPlaceholderText("New feature title"), "Ported backlog");
    await userEvent.selectOptions(within(row).getByLabelText("Under milestone"), "lor-m-0");
    await userEvent.click(within(row).getByRole("button", { name: "Add" }));

    await userEvent.click(within(row).getByRole("button", { name: "+ Capability" }));
    await userEvent.type(within(row).getByPlaceholderText("New capability title"), "TC cards");
    await userEvent.selectOptions(
      within(row).getByLabelText("Under feature"),
      "ext:f-ported-backlog",
    );
    await userEvent.click(within(row).getByRole("button", { name: "Add" }));

    await waitFor(() => expect(screen.queryByText("Import blockers")).not.toBeInTheDocument());
    const { field } = await batchParentRow();
    expect(field.value).toBe("c-tc-cards");
  });

  it("says nothing needs attention rather than rendering an empty stack", async () => {
    // The filter defaults to Needs attention past 12 and is decided once per
    // preview, so the last fix empties it. Without this the region under
    // `Ticket previews` renders zero children and no message — a blank pane.
    renderConfirm({ preview: parentless(13) });
    await screen.findByText(/Needs attention · 13 of 13/);
    await chooseBatchParent("lor-c-0");
    await waitFor(() => expect(screen.queryAllByRole("article")).toHaveLength(0));
    expect(await screen.findByText(/Nothing needs attention/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Show all 13/ }));
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(13));
  });
});

// ---------------------------------------------------------------------------
// lg-carry-product-3281 — the advisory fields, and the gate that made a stale
// note appear only once it had become false.
//
// `Notes` used to render on `preview.warnings.length > 0 && draftIssues.length
// === 0`. The second clause hid a note for exactly as long as its condition
// held and revealed it the instant the condition cleared, which on the real
// corpus meant 56 copies of one frozen sentence appearing above a live
// `Import 57 items`. The server no longer makes any statement about an item's
// parent (proven in server/tests/test_ticket_import.py), and the field renders
// un-gated.
// ---------------------------------------------------------------------------

describe("the advisory fields — Parse errors, Import blockers, Notes", () => {
  const parentless = (count: number, extra: Record<string, unknown> = {}) =>
    preview(batch(count, () => ({ parent: false })), extra);

  /** The Notes row, or null — `queryByText` so absence is assertable. */
  const notesRow = () => screen.queryByText("Notes")?.parentElement ?? null;

  async function enabledBatchParent() {
    const field = await screen.findByLabelText("Parent for items with none");
    await waitFor(() => expect(field).toBeEnabled());
    return field as HTMLSelectElement;
  }

  // -- Criterion 1: setting a parent leaves nothing claiming the import fails

  it("leaves no `import will fail` text and no Notes once every card names a parent", async () => {
    /* The per-card route. Three parentless items, so all three auto-expand
       and all three selects are on screen; the fixed server sends no warning
       for any of them, which is what makes the end state reachable at all. */
    const { container } = renderConfirm({ preview: parentless(3) });
    const selects = await screen.findAllByLabelText("Parent work item");
    await waitFor(() => expect(selects[0]).toBeEnabled());
    // The card's select keys existing containers by row id (`id:cap-0`); the
    // batch default below keys them by external id. Two vocabularies, one
    // question — which is why this criterion names both routes.
    for (const select of selects) await userEvent.selectOptions(select, "id:cap-0");

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /^Import 3 items$/ })).toBeEnabled(),
    );
    expect(screen.queryByText("Import blockers")).not.toBeInTheDocument();
    expect(notesRow()).toBeNull();
    expect(container.textContent).not.toMatch(/import will fail/);
  });

  it("leaves the same end state when the batch parent answers for all of them", async () => {
    /* The second route the criterion names: `importBatchParentSatisfies`
       clears every blocker WITHOUT writing a parent into any item, so a fix
       that only watched the items' own `parent_external_id` would still show
       a stale note here. */
    const { container } = renderConfirm({ preview: parentless(13) });
    await screen.findByText(/Needs attention · 13 of 13/);
    await userEvent.selectOptions(await enabledBatchParent(), "lor-c-0");

    await waitFor(() => expect(screen.queryByText("Import blockers")).not.toBeInTheDocument());
    expect(await screen.findByRole("button", { name: /^Import 13 items/ })).toBeEnabled();
    expect(notesRow()).toBeNull();
    expect(container.textContent).not.toMatch(/import will fail/);
  });

  // -- Criterion 3: the field survives, and renders beside live blockers

  it("renders a note under Notes even while Import blockers is populated", async () => {
    /* The gate's removal, stated as behaviour. A note whose subject the draft
       has not changed — a parse-time note about the file text — is worth
       reading whether or not anything else is also wrong, and hiding it until
       the blockers clear is what made the old note arrive exactly when it had
       stopped being true. */
    renderConfirm({ preview: parentless(3, { warnings: ["two files declare no title"] }) });

    expect(await screen.findByText("Import blockers")).toBeInTheDocument();
    const notes = notesRow() as HTMLElement;
    expect(notes).not.toBeNull();
    expect(within(notes).getByText("two files declare no title")).toBeInTheDocument();
  });

  it("renders the Notes field with no blockers at all, unchanged", async () => {
    // The state the old gate did allow — it must not become the only one.
    renderConfirm({ preview: preview(batch(3), { warnings: ["two files declare no title"] }) });
    const notes = (await screen.findByText("Notes")).parentElement as HTMLElement;
    expect(within(notes).getByText("two files declare no title")).toBeInTheDocument();
    expect(screen.queryByText("Import blockers")).not.toBeInTheDocument();
  });

  it("keeps the fold at the corpus's volume, beside a populated blocker list", async () => {
    /* X: dropping the gate could be done by dropping the whole folded render
       and inlining `preview.warnings.map`, which passes every assertion above
       and reinstates the wall REPEATED names. 56 notes, one row. */
    const many = Array.from({ length: 56 }, (_, n) => `TC-${n}.md: declares no description`);
    renderConfirm({ preview: parentless(13, { warnings: many }) });

    await screen.findByText("Import blockers");
    const rows = within(notesRow() as HTMLElement).getAllByRole("listitem");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("56 items");
    expect(rows[0]).toHaveTextContent("declares no description");
  });

  // -- Criterion 2, client half: the preview says nothing about a parent

  it("says nothing under Notes while the blockers are the ones making the parent claim", async () => {
    /* Criterion 4's last line, in the state the fixed server actually
       produces: 13 parentless items, `warnings: []`. The claim about parents
       is the blockers' alone, made live, and Notes does not repeat it. */
    renderConfirm({ preview: parentless(13) });
    const blockers = (await screen.findByText("Import blockers")).parentElement as HTMLElement;
    expect(within(blockers).getAllByRole("listitem").length).toBeGreaterThan(0);
    expect(notesRow()).toBeNull();
  });

  // -- Criteria 4 and 7: order, tone, label, and no second advisory field

  it("renders Parse errors, Import blockers and Notes in that order, each in its own tone", async () => {
    /* A field's tone is what states whether it blocks the import, so the
       ordering and the three colours are the answer to "which of these cannot
       import, and which are merely worth knowing". */
    renderConfirm({
      preview: parentless(3, {
        errors: ["broken.md: no top-level heading"],
        warnings: ["two files declare no title"],
      }),
    });
    await screen.findByText("Notes");

    const advisory = ["Parse errors", "Import blockers", "Notes"];
    const labels = Array.from(document.querySelectorAll(".modal-field-label"))
      .map((node) => node.textContent ?? "")
      .filter((text) => advisory.includes(text));
    expect(labels).toEqual(advisory);

    const listOf = (label: string) =>
      within(screen.getByText(label).parentElement as HTMLElement).getByRole("list");
    expect(listOf("Parse errors")).toHaveStyle({ color: "var(--rdl)" });
    expect(listOf("Import blockers")).toHaveStyle({ color: "var(--amb)" });
    expect(listOf("Notes")).toHaveStyle({ color: "var(--txm)" });
  });

  it("leaves the Notes label bare — no badge, icon or parenthetical, and no second field", async () => {
    // ui-design decided both against deliberately (artifact 1f85fc01): a badge
    // would make an advisory field read as a blocker.
    renderConfirm({ preview: parentless(3, { warnings: ["two files declare no title"] }) });
    const label = await screen.findByText("Notes");
    expect(label.textContent).toBe("Notes");
    expect(screen.getAllByText("Notes")).toHaveLength(1);
    const notes = label.parentElement as HTMLElement;
    expect(within(notes).queryByRole("img")).not.toBeInTheDocument();
  });

  // -- Criteria 5 and 12: Notes carries no control and takes no focus

  it("puts no control in the Notes field and no tab stop in it", async () => {
    renderConfirm({ preview: parentless(3, { warnings: ["two files declare no title"] }) });
    const notes = (await screen.findByText("Notes")).parentElement as HTMLElement;
    expect(
      notes.querySelectorAll("button, select, input, textarea, a[href], [tabindex]"),
    ).toHaveLength(0);
  });

  // -- Criterion 9: an empty advisory field renders nothing, never a bare label

  it("renders no Notes label at all when there are no notes", async () => {
    /* X: un-gating by deleting the whole condition rather than one clause
       would render `Notes` over an empty list on every clean batch, and an
       empty-but-present field reads as "failed to load" rather than "no
       notes". Both the clean case and the blocked case are checked, because
       only the second one changed. */
    renderConfirm({ preview: preview(batch(3)) });
    await screen.findByRole("button", { name: /^Import 3 items$/ });
    expect(notesRow()).toBeNull();
    expect(screen.queryByText("Parse errors")).not.toBeInTheDocument();
  });

  it("renders no Notes label when the batch is blocked and carries no notes", async () => {
    renderConfirm({ preview: parentless(3) });
    await screen.findByText("Import blockers");
    expect(notesRow()).toBeNull();
  });
});
