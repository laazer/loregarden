/**
 * The plan review pane at production volume (UI-REAL-DATA).
 *
 * 334 items across 4 workspaces, 604 edges, measured read-only on
 * `data/loregarden.db` (the `init-tinkercg-build-1` subtree) and recorded on the
 * ticket. NOT the plan document's earlier 139-key figure: that was true at
 * planning time, and PLAN-DOGFOOD is the criterion measured against it. A
 * surface that works at 334 works at 139; the converse is what fails.
 *
 * `findUsabilityProblems` runs over the rendered DOM with zero unread hits. That
 * check only sees shapes at volume — a card list of 334 rows, a long list with
 * no way to narrow it — which is why it runs here and not on the two-row
 * fixtures next door.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { findUsabilityProblems } from "../../../../lib/usabilityCheck";
import { TicketPlanReview } from "../TicketPlanReview";
import {
  MEASURED,
  PLAN_WORKSPACES,
  planReviewDocuments,
  planReviewDraft,
} from "../../../../test/fixtures/planReviewProdShape";

const DOCUMENTS = planReviewDocuments();

function renderAtVolume(items = planReviewDraft()) {
  return render(
    <TicketPlanReview
      items={items}
      documents={DOCUMENTS}
      planWorkspaces={[...PLAN_WORKSPACES]}
      commitState="idle"
      ledger={null}
      onToggleInclude={jest.fn()}
      onOpenItem={jest.fn()}
      onCommit={jest.fn()}
    />,
  );
}

/**
 * The workspace filter, found by role. `getByLabelText` reads `.labels` on every
 * labelable element in the document, and jsdom answers each read by walking the
 * whole tree: with 334 row checkboxes that is quadratic, 1.4 s on an idle
 * machine and past the 20 s test timeout on a loaded one. By role it is 65 ms.
 */
function workspaceFilter(): HTMLElement {
  return screen.getByRole("combobox", { name: /^Workspace/i });
}

describe("the scenario the pane is rendered over", () => {
  const items = planReviewDraft();

  it("is the measured item count across the measured workspaces", () => {
    expect(items).toHaveLength(MEASURED.items);
    const bySlug = new Map<string, number>();
    for (const item of items) {
      bySlug.set(item.workspace_slug, (bySlug.get(item.workspace_slug) ?? 0) + 1);
    }
    for (const slug of PLAN_WORKSPACES) {
      expect(bySlug.get(slug)).toBe(MEASURED.byWorkspace[slug]);
    }
    expect(bySlug.get("")).toBe(1); // the one workspace-less initiative
  });

  it("holds enough edges that the +N cell and the grouping are exercised", () => {
    const dependencies = items.reduce((total, item) => total + item.depends_on.length, 0);
    const relations = items.reduce((total, item) => total + item.related_to.length, 0);

    // Floors rather than equalities: the generator reproduces the measured
    // DISTRIBUTION, and a floor is what the pane's shape actually depends on.
    expect(dependencies).toBeGreaterThanOrEqual(300);
    expect(relations).toBeGreaterThanOrEqual(90);
    expect(dependencies + relations).toBeGreaterThanOrEqual(400);
  });

  it("holds items with no edge, and items with more than three", () => {
    const counts = items.map((item) => item.depends_on.length + item.related_to.length);

    expect(counts.filter((count) => count === 0).length).toBeGreaterThanOrEqual(60);
    expect(counts.filter((count) => count > 3).length).toBeGreaterThanOrEqual(20);
    expect(Math.max(...counts)).toBeGreaterThanOrEqual(12);
  });

  it("holds dependency edges that cross a workspace, and edges outside the subtree", () => {
    const slugByRef = new Map(items.map((item) => [item.ref, item.workspace_slug]));
    let crossing = 0;
    let outside = 0;
    for (const item of items) {
      for (const edge of item.depends_on) {
        const target = slugByRef.get(edge);
        if (target === undefined) outside += 1;
        else if (target !== item.workspace_slug && target !== "" && item.workspace_slug !== "") {
          crossing += 1;
        }
      }
    }

    expect(crossing).toBeGreaterThanOrEqual(20);
    expect(outside).toBeGreaterThanOrEqual(20);
  });

  it("holds descriptions and criteria at the measured medians", () => {
    const lengths = items.map((item) => item.description.length).sort((a, b) => a - b);
    const median = lengths[Math.floor(lengths.length / 2)];

    expect(median).toBeGreaterThanOrEqual(1000);
    expect(items.some((item) => item.acceptance_criteria.length >= 5)).toBe(true);
  });
});

describe("the pane at that volume", () => {
  it("reports no usability problems", () => {
    const { container } = renderAtVolume();

    const problems = findUsabilityProblems(container);

    expect(problems).toEqual([]);
  });

  it("draws one row per item, not a truncated page of them", () => {
    const { container } = renderAtVolume();

    // Header row plus one group header per workspace plus 334 item rows.
    expect(container.querySelectorAll("tbody tr[data-ref]").length).toBe(MEASURED.items);
  });

  it("draws one tbody per workspace in the draft", () => {
    const { container } = renderAtVolume();

    // Four workspaces plus the workspace-less initiative, counted on the ITEM
    // table: the document index below is a second table and carries a tbody of
    // its own, which `renders the whole document index as the second table`
    // asserts the rows of.
    const itemTable = container.querySelectorAll("table")[0];
    expect(itemTable.querySelectorAll("tbody").length).toBe(PLAN_WORKSPACES.length + 1);
  });

  it("narrows to one workspace from the filter bar", async () => {
    const user = userEvent.setup();
    const { container } = renderAtVolume();

    await user.selectOptions(workspaceFilter(), "tinkercg");

    expect(container.querySelectorAll("tbody tr[data-ref]").length).toBe(
      MEASURED.byWorkspace.tinkercg,
    );
  });

  it("reports no usability problems once narrowed to one workspace either", async () => {
    // 70 rows is still past LONG_LIST; narrowing must not drop the filter bar
    // that keeps the check quiet.
    const user = userEvent.setup();
    const { container } = renderAtVolume();

    await user.selectOptions(workspaceFilter(), "tinkercg");

    expect(findUsabilityProblems(container)).toEqual([]);
  });

  it("names the real counts on the commit button", () => {
    renderAtVolume();

    expect(
      screen.getByRole("button", { name: `Create ${MEASURED.items} items across 4 workspaces` }),
    ).toBeTruthy();
  });

  it("marks only the unresolvable rows when the draft carries some", () => {
    const { container } = renderAtVolume(planReviewDraft({ unresolvableRefs: 3 }));

    const marks = Array.from(container.querySelectorAll(".status-chip")).filter((chip) =>
      chip.textContent?.includes("Unresolvable"),
    );

    expect(marks).toHaveLength(3);
    expect(screen.getByRole("button", { name: /^Create / })).toBeDisabled();
  });

  it("renders the whole document index as the second table", () => {
    const { container } = renderAtVolume();

    const tables = Array.from(container.querySelectorAll("table"));
    expect(tables).toHaveLength(2);
    expect(tables[1].querySelectorAll("tbody tr").length).toBe(DOCUMENTS.length);
  });

  it("reports no usability problems for the document table either", () => {
    const { container } = renderAtVolume();

    const documentTable = container.querySelectorAll("table")[1];

    expect(findUsabilityProblems(documentTable as HTMLElement)).toEqual([]);
  });
});

describe("editing at volume", () => {
  it("opens the row the operator clicked, not the first one", async () => {
    const user = userEvent.setup();
    const items = planReviewDraft();
    const onOpenItem = jest.fn();
    render(
      <TicketPlanReview
        items={items}
        documents={DOCUMENTS}
        planWorkspaces={[...PLAN_WORKSPACES]}
        commitState="idle"
        ledger={null}
        onToggleInclude={jest.fn()}
        onOpenItem={onOpenItem}
        onCommit={jest.fn()}
      />,
    );
    const target = items[200];

    await user.click(screen.getByRole("button", { name: `Open ${target.title}` }));

    expect(onOpenItem).toHaveBeenCalledWith(target.ref);
  });

  it("toggles the row the operator clicked, not the first one", async () => {
    const user = userEvent.setup();
    const items = planReviewDraft();
    const onToggleInclude = jest.fn();
    render(
      <TicketPlanReview
        items={items}
        documents={DOCUMENTS}
        planWorkspaces={[...PLAN_WORKSPACES]}
        commitState="idle"
        ledger={null}
        onToggleInclude={onToggleInclude}
        onOpenItem={jest.fn()}
        onCommit={jest.fn()}
      />,
    );
    const target = items[300];

    await user.click(screen.getByRole("checkbox", { name: `Include ${target.title}` }));

    expect(onToggleInclude).toHaveBeenCalledWith(target.ref, false);
  });
});
