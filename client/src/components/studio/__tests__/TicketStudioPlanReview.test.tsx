/**
 * The plan review surface: its question, and its one action.
 *
 * Covers UI-QUESTION and UI-ACTION. The component under test is
 * `TicketStudioPlanReview` — new in this ticket — and every assertion here is on
 * rendered DOM, not on props handed down: a table that renders the right
 * `aria-sort` is useless if the rows are not actually in that order.
 *
 * Props contract this stage fixes, since the criteria specify the SURFACE and
 * not the signature:
 *
 *   items, documents, planWorkspaces, commitState, ledger, onToggleInclude,
 *   onOpenItem, onCommit
 *
 * where `commitState` is "idle" | "pending" | "error" and `ledger` carries
 * `{ items, edges, total_items, total_edges }`. Recorded as an assumption on
 * the ticket; if implement picks another signature these tests move with it and
 * the behaviour they pin does not.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { TicketStudioPlanReview } from "../TicketStudioPlanReview";
import {
  PLAN_WORKSPACES,
  planReviewDocuments,
  planReviewDraft,
} from "../../../test/fixtures/planReviewProdShape";

import type { TicketStudioDraftItem } from "../../../api/types";

function item(
  ref: string,
  overrides: Partial<TicketStudioDraftItem> = {},
): TicketStudioDraftItem {
  return {
    ref,
    work_item_type: "feature",
    parent_ref: null,
    title: `Item ${ref}`,
    description: "",
    acceptance_criteria: [],
    priority: 2,
    workspace_slug: "loregarden",
    depends_on: [],
    related_to: [],
    selected: true,
    ...overrides,
  };
}

function renderReview(props: Partial<React.ComponentProps<typeof TicketStudioPlanReview>> = {}) {
  const onCommit = jest.fn();
  const onOpenItem = jest.fn();
  const onToggleInclude = jest.fn();
  const view = render(
    <TicketStudioPlanReview
      items={props.items ?? [item("a")]}
      documents={props.documents ?? []}
      planWorkspaces={props.planWorkspaces ?? [...PLAN_WORKSPACES]}
      commitState={props.commitState ?? "idle"}
      ledger={props.ledger ?? null}
      onToggleInclude={props.onToggleInclude ?? onToggleInclude}
      onOpenItem={props.onOpenItem ?? onOpenItem}
      onCommit={props.onCommit ?? onCommit}
      {...props}
    />,
  );
  return { ...view, onCommit, onOpenItem, onToggleInclude };
}

function rowTitles(): string[] {
  return screen
    .getAllByRole("row")
    .map((row) => within(row).queryByRole("button", { name: /^Open / })?.textContent ?? "")
    .filter(Boolean);
}

// --- UI-QUESTION: a real table, with the six columns ---------------------------

describe("the item table", () => {
  it("is a real table, not the card list", () => {
    const { container } = renderReview({ items: [item("a"), item("b")] });

    expect(container.querySelector("table")).not.toBeNull();
    expect(container.querySelectorAll(".ticket-draft-card")).toHaveLength(0);
  });

  it("carries exactly the six specified columns, in order", () => {
    renderReview();

    const headers = screen
      .getAllByRole("columnheader")
      .map((header) => header.textContent?.replace(/[↑↓]/g, "").trim());

    expect(headers).toEqual(["Include", "Type", "Ref", "Title", "Waits for", "Relates to"]);
  });

  it("marks every column header as a column scope", () => {
    const { container } = renderReview();

    for (const header of Array.from(container.querySelectorAll("thead th"))) {
      expect(header.getAttribute("scope")).toBe("col");
    }
  });

  it("puts aria-sort on the sorted header and nowhere else", () => {
    const { container } = renderReview({ items: [item("a"), item("b")] });

    const sorted = Array.from(container.querySelectorAll("thead th")).filter(
      (header) => (header.getAttribute("aria-sort") ?? "none") !== "none",
    );

    expect(sorted).toHaveLength(1);
  });

  it("puts the sort control inside the header cell it sorts", () => {
    const { container } = renderReview();

    const workspaceSort = screen.getByRole("button", { name: /Sort by workspace/i });

    expect(workspaceSort.closest("th")).not.toBeNull();
    expect(container.querySelector("thead")?.contains(workspaceSort)).toBe(true);
  });

  it("renders refs in the mono, tabular-numbers treatment", () => {
    const { container } = renderReview({ items: [item("a")] });

    const refCell = container.querySelector("td.plan-review-ref");
    expect(refCell).not.toBeNull();
    expect(refCell?.className).toMatch(/plan-review-ref/);
  });
});

describe("the default order", () => {
  it("is workspace, then the draft's own parent-first order — never alphabetical", () => {
    const items = [
      item("m-z", { work_item_type: "milestone", workspace_slug: "tinkercg", title: "Zulu milestone" }),
      item("z-child", { parent_ref: "m-z", workspace_slug: "tinkercg", title: "Zulu child" }),
      item("m-a", { work_item_type: "milestone", workspace_slug: "loregarden", title: "Alpha milestone" }),
      item("a-child", { parent_ref: "m-a", workspace_slug: "loregarden", title: "Alpha child" }),
    ];
    renderReview({ items });

    const titles = rowTitles();

    // Grouped by workspace, and inside each group the parent precedes its child.
    expect(titles.indexOf("Alpha milestone")).toBeLessThan(titles.indexOf("Alpha child"));
    expect(titles.indexOf("Zulu milestone")).toBeLessThan(titles.indexOf("Zulu child"));
  });

  it("keeps the parent above its child even when the child sorts first by title", () => {
    // "A plan read out of hierarchy order cannot be checked against its brief."
    // An alphabetical default passes the test above when the fixture happens to
    // be alphabetical; this one cannot.
    const items = [
      item("m", { work_item_type: "milestone", title: "Zebra parent" }),
      item("c", { parent_ref: "m", title: "Aardvark child" }),
    ];
    renderReview({ items });

    expect(rowTitles()).toEqual(["Zebra parent", "Aardvark child"]);
  });
});

describe("workspace grouping", () => {
  it("renders one tbody per workspace with a counted group header, always", () => {
    const items = [
      item("a", { workspace_slug: "loregarden" }),
      item("b", { workspace_slug: "loregarden" }),
      item("c", { workspace_slug: "tinkercg" }),
    ];
    const { container } = renderReview({ items });

    expect(container.querySelectorAll("tbody").length).toBe(2);
    expect(screen.getByText(/loregarden.*2/)).toBeTruthy();
    expect(screen.getByText(/tinkercg.*1/)).toBeTruthy();
  });

  it("groups even a single-workspace draft, because the header is always on", () => {
    const { container } = renderReview({ items: [item("a")] });

    expect(container.querySelectorAll("tbody").length).toBe(1);
    expect(screen.getByText(/loregarden/)).toBeTruthy();
  });

  it("groups the workspace-less initiative apart from the workspaces", () => {
    const items = [
      item("init", { work_item_type: "initiative", workspace_slug: "", title: "TinkerCG build" }),
      item("a", { workspace_slug: "loregarden" }),
    ];
    const { container } = renderReview({ items });

    expect(container.querySelectorAll("tbody").length).toBe(2);
  });
});

describe("the filter bar", () => {
  it("is rendered on a two-row draft, not only past a row count", () => {
    renderReview({ items: [item("a"), item("b")] });

    expect(screen.getByRole("group", { name: /filter/i })).toBeTruthy();
  });

  it("offers exactly the three specified facets", () => {
    renderReview({ items: [item("a", { workspace_slug: "loregarden" })] });

    const bar = screen.getByRole("group", { name: /filter/i });
    expect(within(bar).getByLabelText(/Workspace/i)).toBeTruthy();
    expect(within(bar).getByText(/^Type$/i)).toBeTruthy();
    expect(within(bar).getByText(/Only unresolvable/i)).toBeTruthy();
  });

  it("counts each facet value", () => {
    const items = [
      item("a", { workspace_slug: "loregarden" }),
      item("b", { workspace_slug: "loregarden" }),
      item("c", { workspace_slug: "tinkercg" }),
    ];
    renderReview({ items });

    const picker = screen.getByLabelText(/Workspace/i);
    expect(within(picker).getByRole("option", { name: /loregarden \(2\)/ })).toBeTruthy();
    expect(within(picker).getByRole("option", { name: /tinkercg \(1\)/ })).toBeTruthy();
  });

  it("narrows the table to the picked workspace", async () => {
    const user = userEvent.setup();
    const items = [
      item("a", { workspace_slug: "loregarden", title: "Home item" }),
      item("b", { workspace_slug: "tinkercg", title: "Away item" }),
    ];
    renderReview({ items });

    await user.selectOptions(screen.getByLabelText(/Workspace/i), "tinkercg");

    expect(rowTitles()).toEqual(["Away item"]);
  });
});

describe("the edge cells", () => {
  it("shows at most two refs then a +N more", () => {
    const items = [
      item("a"),
      item("b"),
      item("c"),
      item("d"),
      item("e"),
      item("target", { depends_on: ["a", "b", "c", "d", "e"] }),
    ];
    const { container } = renderReview({ items });

    const row = screen
      .getAllByRole("row")
      .find((candidate) => within(candidate).queryByText("target"));
    const cell = row?.querySelector("td.plan-review-waits-for");
    expect(cell?.textContent).toContain("+3 more");
    expect(container.textContent).not.toContain("+5 more");
  });

  it("shows both refs with no +N when there are exactly two", () => {
    // Boundary: "at most 2 refs THEN +N" must not render "+0 more".
    const items = [item("a"), item("b"), item("target", { depends_on: ["a", "b"] })];
    renderReview({ items });

    expect(screen.queryByText(/\+0 more/)).toBeNull();
  });

  it("renders an empty cell, not a placeholder row, for an item with no edges", () => {
    const { container } = renderReview({ items: [item("a")] });

    expect(container.querySelector("td.plan-review-waits-for")?.textContent?.trim()).toBe("");
  });
});

describe("the document index", () => {
  it("is a second table below, with its own four columns", () => {
    const { container } = renderReview({
      items: [item("a")],
      documents: [
        { ref: "d-1", ticket_ref: "a", kind: "plan", title: "Phasing plan", summary: "Phases" },
      ],
    });

    const tables = Array.from(container.querySelectorAll("table"));
    expect(tables.length).toBe(2);
    const headers = Array.from(tables[1].querySelectorAll("th")).map((th) => th.textContent?.trim());
    expect(headers).toEqual(["Document", "Kind", "On ticket", "Summary"]);
  });

  it("does not put documents in the item table", () => {
    const { container } = renderReview({
      items: [item("a")],
      documents: [
        { ref: "d-1", ticket_ref: "a", kind: "plan", title: "Phasing plan", summary: "Phases" },
      ],
    });

    const itemTable = container.querySelectorAll("table")[0];
    expect(within(itemTable as HTMLElement).queryByText("Phasing plan")).toBeNull();
  });

  it("renders no second table at all when the plan has no documents", () => {
    const { container } = renderReview({ items: [item("a")], documents: [] });

    expect(container.querySelectorAll("table").length).toBe(1);
  });
});

// --- UI-ACTION ------------------------------------------------------------------

describe("the commit button", () => {
  it("names the item count and the workspace count", () => {
    const items = [
      item("a", { workspace_slug: "loregarden" }),
      item("b", { workspace_slug: "tinkercg" }),
      item("c", { workspace_slug: "tinkercg" }),
    ];
    renderReview({ items });

    expect(screen.getByRole("button", { name: "Create 3 items across 2 workspaces" })).toBeTruthy();
  });

  it("counts only the INCLUDED items and the workspaces they are in", () => {
    // An implementation counting `items.length` passes the test above.
    const items = [
      item("a", { workspace_slug: "loregarden" }),
      item("b", { workspace_slug: "tinkercg", selected: false }),
    ];
    renderReview({ items });

    expect(screen.getByRole("button", { name: "Create 1 items across 1 workspaces" })).toBeTruthy();
  });

  it("does not count the workspace-less initiative as a workspace", () => {
    const items = [
      item("init", { work_item_type: "initiative", workspace_slug: "" }),
      item("a", { workspace_slug: "loregarden" }),
    ];
    renderReview({ items });

    expect(screen.getByRole("button", { name: "Create 2 items across 1 workspaces" })).toBeTruthy();
  });

  it("calls onCommit when pressed", async () => {
    const user = userEvent.setup();
    const { onCommit } = renderReview({ items: [item("a")] });

    await user.click(screen.getByRole("button", { name: /^Create / }));

    expect(onCommit).toHaveBeenCalledTimes(1);
  });
});

describe("the unresolvable-edge marker — the surface's one signature move", () => {
  const items = () => [
    item("a"),
    item("bad", { depends_on: ["ghost"], related_to: ["a"] }),
  ];

  it("marks the offending CELL, not the row", () => {
    const { container } = renderReview({ items: items() });

    const marks = Array.from(container.querySelectorAll(".status-chip")).filter((chip) =>
      chip.textContent?.includes("Unresolvable"),
    );

    expect(marks).toHaveLength(1);
    expect(marks[0].closest("td")?.className).toContain("plan-review-waits-for");
  });

  it("leaves the resolvable cell on the same row unmarked", () => {
    const { container } = renderReview({ items: items() });

    const relatesCell = Array.from(container.querySelectorAll("td.plan-review-relates-to")).find(
      (cell) => cell.textContent?.includes("a"),
    );

    expect(relatesCell?.textContent).not.toContain("Unresolvable");
  });

  it("does not mark an edge that names an existing external id", () => {
    // R3: 33 of 236 reference edges point at tickets predating the plan. A
    // ref-only resolver marks every one of them red and disables the commit.
    const { container } = renderReview({
      items: [item("a", { depends_on: ["lg-carry-product-999"] })],
    });

    expect(container.textContent).not.toContain("Unresolvable");
  });

  it("marks a relation target too, not only a dependency", () => {
    const { container } = renderReview({ items: [item("a", { related_to: ["ghost"] })] });

    const mark = Array.from(container.querySelectorAll(".status-chip")).find((chip) =>
      chip.textContent?.includes("Unresolvable"),
    );

    expect(mark?.closest("td")?.className).toContain("plan-review-relates-to");
  });

  it("disables the commit while any marker exists, and names the count in its title", () => {
    renderReview({
      items: [item("a", { depends_on: ["ghost"] }), item("b", { related_to: ["ghost-2"] })],
    });

    const button = screen.getByRole("button", { name: /^Create / });
    expect(button).toBeDisabled();
    expect(button.getAttribute("title")).toMatch(/2/);
  });

  it("re-enables the commit once nothing is unresolvable", () => {
    renderReview({ items: [item("a")] });

    expect(screen.getByRole("button", { name: /^Create / })).not.toBeDisabled();
  });

  it("ignores an edge on an EXCLUDED row when deciding whether to disable", () => {
    // The commit never creates that row or its edges, so blocking on it strands
    // the operator on a row they already said no to.
    renderReview({ items: [item("a"), item("bad", { selected: false, depends_on: ["ghost"] })] });

    expect(screen.getByRole("button", { name: /^Create / })).not.toBeDisabled();
  });
});

describe("editing a row", () => {
  it("opens the modal from the row's title button, never inline", async () => {
    const user = userEvent.setup();
    const { onOpenItem, container } = renderReview({ items: [item("a", { title: "Open me" })] });

    await user.click(screen.getByRole("button", { name: "Open Open me" }));

    expect(onOpenItem).toHaveBeenCalledWith("a");
    expect(container.querySelector("td input[type='text']")).toBeNull();
  });

  it("gives every control a screen-readable name", () => {
    renderReview({ items: [item("a", { title: "Named row" })] });

    expect(screen.getByRole("checkbox", { name: "Include Named row" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open Named row" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sort by workspace" })).toBeTruthy();
  });

  it("toggles inclusion through the row checkbox", async () => {
    const user = userEvent.setup();
    const { onToggleInclude } = renderReview({ items: [item("a", { title: "Named row" })] });

    await user.click(screen.getByRole("checkbox", { name: "Include Named row" }));

    expect(onToggleInclude).toHaveBeenCalledWith("a", false);
  });
});

describe("the fixture the prod-shape tests use", () => {
  it("is the measured volume, so those tests are not run on a toy", () => {
    expect(planReviewDraft()).toHaveLength(334);
    expect(planReviewDocuments().length).toBe(76);
  });
});

// --- the break pass: mutations the tests above leave alive ---------------------

describe("truncation and the marker, together", () => {
  it("still marks the cell when the unresolvable ref is past the second one shown", () => {
    // The worst defect this surface can ship: the edge cell shows "a, b +3 more",
    // the ghost is one of the three, and the commit button is enabled. Every
    // marker test above uses a one-edge cell and passes under it.
    const items = [
      item("a"),
      item("b"),
      item("c"),
      item("d"),
      item("target", { depends_on: ["a", "b", "c", "d", "ghost"] }),
    ];
    const { container } = renderReview({ items });

    const cell = Array.from(container.querySelectorAll("td.plan-review-waits-for")).find((td) =>
      td.textContent?.includes("+3 more"),
    );

    expect(cell?.textContent).toContain("Unresolvable");
    expect(screen.getByRole("button", { name: /^Create / })).toBeDisabled();
  });

  it("counts every unresolvable edge in the title, not every unresolvable row", () => {
    // "not on the row, since many items carry more than three edges and a row
    // badge would not say which" — the count has to match the markers.
    renderReview({ items: [item("a", { depends_on: ["ghost-1"], related_to: ["ghost-2"] })] });

    expect(screen.getByRole("button", { name: /^Create / }).getAttribute("title")).toMatch(/2/);
  });
});

describe("the Only unresolvable filter", () => {
  it("narrows to the rows carrying a marker", async () => {
    const user = userEvent.setup();
    renderReview({
      items: [
        item("fine", { title: "Fine row" }),
        item("broken", { title: "Broken row", depends_on: ["ghost"] }),
      ],
    });

    await user.click(screen.getByText(/Only unresolvable/i));

    expect(rowTitles()).toEqual(["Broken row"]);
  });

  it("counts the unresolvable rows on the facet", () => {
    renderReview({
      items: [item("fine"), item("broken", { depends_on: ["ghost"] })],
    });

    expect(screen.getByText(/Only unresolvable.*1/)).toBeTruthy();
  });
});

describe("sorting", () => {
  it("keeps the workspace grouping when the operator sorts by another column", async () => {
    const user = userEvent.setup();
    const { container } = renderReview({
      items: [
        item("a", { workspace_slug: "loregarden", title: "Zulu" }),
        item("b", { workspace_slug: "tinkercg", title: "Alpha" }),
      ],
    });

    await user.click(screen.getByRole("button", { name: /Sort by title/i }));

    // Sorting reorders rows INSIDE each group; it does not dissolve the groups.
    expect(container.querySelectorAll("tbody").length).toBe(2);
  });

  it("moves aria-sort to the header the operator sorted by", async () => {
    const user = userEvent.setup();
    const { container } = renderReview({ items: [item("a"), item("b")] });

    await user.click(screen.getByRole("button", { name: /Sort by title/i }));

    const titleHeader = Array.from(container.querySelectorAll("thead th")).find((header) =>
      header.textContent?.includes("Title"),
    );
    expect(titleHeader?.getAttribute("aria-sort")).not.toBe("none");
    const sorted = Array.from(container.querySelectorAll("thead th")).filter(
      (header) => (header.getAttribute("aria-sort") ?? "none") !== "none",
    );
    expect(sorted).toHaveLength(1);
  });
});

describe("the empty-draft table", () => {
  it("renders no table header over zero rows", () => {
    // A bare header with no body reads as a surface that failed to load.
    const { container } = renderReview({ items: [] });

    expect(container.querySelector("table")).toBeNull();
  });
});
