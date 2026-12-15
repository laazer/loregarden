/**
 * The plan review surface's five states, verbatim where the criteria are verbatim.
 *
 * Covers UI-STATE-LOADING, UI-STATE-EMPTY, UI-STATE-ERROR, UI-STATE-INFLIGHT and
 * UI-STATE-KEYBOARD-AND-MOTION. The copy in these criteria is quoted character
 * for character, including the curly quotes around “Expand” and the ellipsis
 * characters, because that copy is the recovery instruction a half-committed
 * plan leaves behind — a paraphrase of it is a different instruction.
 *
 * Props this file adds to the contract `TicketStudioPlanReview.test.tsx` states:
 * `isLoading`, `error`, `onResume`, `onScope`, `onClearFilters`.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { TicketStudioPlanReview } from "../TicketStudioPlanReview";
import { PLAN_WORKSPACES } from "../../../test/fixtures/planReviewProdShape";

import type { TicketStudioDraftItem } from "../../../api/types";

function item(ref: string, overrides: Partial<TicketStudioDraftItem> = {}): TicketStudioDraftItem {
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

type Props = React.ComponentProps<typeof TicketStudioPlanReview>;

function renderReview(props: Partial<Props> = {}) {
  const handlers = {
    onToggleInclude: jest.fn(),
    onOpenItem: jest.fn(),
    onCommit: jest.fn(),
    onResume: jest.fn(),
    onScope: jest.fn(),
  };
  const view = render(
    <TicketStudioPlanReview
      items={[item("a")]}
      documents={[]}
      planWorkspaces={[...PLAN_WORKSPACES]}
      commitState="idle"
      ledger={null}
      {...handlers}
      {...props}
    />,
  );
  return { ...view, ...handlers };
}

const LEDGER_MID_COMMIT = {
  items: Object.fromEntries(
    Array.from({ length: 60 }, (_, index) => [`n-${index}`, `lg-carry-product-${index}`]),
  ),
  edges: [] as string[],
  total_items: 129,
  total_edges: 236,
};

// --- UI-STATE-LOADING ----------------------------------------------------------

describe("loading", () => {
  it("stands a list skeleton of eight rows in for the table", () => {
    const { container } = renderReview({ isLoading: true, items: [] });

    const skeleton = screen.getByTestId("pane-skeleton");
    expect(skeleton.getAttribute("data-variant")).toBe("list");
    expect(screen.getByText("Loading the draft plan…")).toBeTruthy();
    expect(container.querySelector("table")).toBeNull();
  });

  it("draws nothing at all when the draft is already held", () => {
    // Under SKELETON_WAIT_MS the pane has its rows: a skeleton here is a flash.
    const { container } = renderReview({ isLoading: true, items: [item("a")] });

    expect(screen.queryByTestId("pane-skeleton")).toBeNull();
    expect(container.querySelector("table")).not.toBeNull();
  });

  it("keeps the filter bar and the workspace picker live while it loads", async () => {
    const user = userEvent.setup();
    renderReview({ isLoading: true, items: [] });

    const picker = screen.getByLabelText(/Workspace/i);
    expect(picker).not.toBeDisabled();
    await user.selectOptions(picker, "tinkercg");
    expect((picker as HTMLSelectElement).value).toBe("tinkercg");
  });

  it("applies a filter set before the rows land, when they land", async () => {
    const user = userEvent.setup();
    const { rerender } = renderReview({ isLoading: true, items: [] });

    await user.selectOptions(screen.getByLabelText(/Workspace/i), "tinkercg");
    rerender(
      <TicketStudioPlanReview
        items={[
          item("home", { workspace_slug: "loregarden", title: "Home item" }),
          item("away", { workspace_slug: "tinkercg", title: "Away item" }),
        ]}
        documents={[]}
        planWorkspaces={[...PLAN_WORKSPACES]}
        commitState="idle"
        ledger={null}
        onToggleInclude={jest.fn()}
        onOpenItem={jest.fn()}
        onCommit={jest.fn()}
      />,
    );

    expect(screen.queryByText("Home item")).toBeNull();
    expect(screen.getByText("Away item")).toBeTruthy();
  });
});

// --- UI-STATE-EMPTY --------------------------------------------------------------

const EMPTY_COPY =
  "No draft items yet. Scope the brief to propose an initiative, its milestones and the tickets under them — one workspace at a time with “Expand”.";

describe("empty", () => {
  it("renders the empty copy verbatim with a live Scope the brief button", () => {
    const { onScope } = renderReview({ items: [] });

    expect(screen.getByText(EMPTY_COPY)).toBeTruthy();
    const button = screen.getByRole("button", { name: "Scope the brief" });
    expect(button).not.toBeDisabled();
    expect(onScope).not.toHaveBeenCalled();
  });

  it("renders the filtered-to-nothing copy instead, with a live Clear filters", async () => {
    const user = userEvent.setup();
    renderReview({
      items: [
        item("a", { workspace_slug: "loregarden" }),
        item("b", { workspace_slug: "loregarden" }),
        item("c", { workspace_slug: "loregarden" }),
      ],
    });

    await user.selectOptions(screen.getByLabelText(/Workspace/i), "tinkercg");

    expect(screen.getByText("No items match these filters. 3 items in the draft.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Clear filters" })).not.toBeDisabled();
    expect(screen.queryByText(EMPTY_COPY)).toBeNull();
  });

  it("clears the filters and brings the rows back", async () => {
    const user = userEvent.setup();
    renderReview({ items: [item("a", { title: "Only item" })] });

    await user.selectOptions(screen.getByLabelText(/Workspace/i), "tinkercg");
    await user.click(screen.getByRole("button", { name: "Clear filters" }));

    expect(screen.getByText("Only item")).toBeTruthy();
  });

  it("neither empty state looks like the error state", () => {
    const { container } = renderReview({ items: [] });

    expect(container.querySelectorAll("[role='alert']")).toHaveLength(0);
    expect(container.textContent).not.toMatch(/could not|failed|error/i);
  });
});

// --- UI-STATE-ERROR ----------------------------------------------------------------

const COMMIT_FAILURE_COPY =
  "Creating the plan stopped at item 60 of 129. 59 items exist. Resume to finish; nothing is created twice.";

describe("a failed read on a pane that already has rows", () => {
  it("reports once through StaleReadNotice and keeps the last-good rows", () => {
    const { container } = renderReview({
      items: [item("a", { title: "Last good row" })],
      error: new Error("the read failed"),
    });

    expect(container.querySelectorAll(".stale-read-notice")).toHaveLength(1);
    expect(screen.getByText("Last good row")).toBeTruthy();
  });

  it("offers no control and no tab stop inside that notice", () => {
    // StaleReadNotice's own contract; asserted at the call site because a
    // button added beside it inside the same region breaks it just as well.
    const { container } = renderReview({
      items: [item("a")],
      error: new Error("the read failed"),
    });

    const notice = container.querySelector(".stale-read-notice");
    expect(notice?.querySelectorAll("button, a[href], input, select")).toHaveLength(0);
  });

  it("blanks nothing — the table is still drawn", () => {
    const { container } = renderReview({
      items: [item("a")],
      error: new Error("the read failed"),
    });

    expect(container.querySelector("table")).not.toBeNull();
  });
});

describe("a failed or interrupted commit", () => {
  const failed = {
    commitState: "error" as const,
    ledger: { ...LEDGER_MID_COMMIT, items: Object.fromEntries(
      Array.from({ length: 59 }, (_, index) => [`n-${index}`, `lg-carry-product-${index}`]),
    ) },
    error: new Error("the commit failed"),
    items: [item("a")],
  };

  it("reports the recovery copy verbatim, with the real ledger counts", () => {
    renderReview(failed);

    expect(screen.getByText(COMMIT_FAILURE_COPY)).toBeTruthy();
  });

  it("reads the counts off the ledger rather than hardcoding them", () => {
    // The literal 60/129 above is the criterion's example, not the only case.
    renderReview({
      ...failed,
      ledger: {
        items: { "n-0": "lg-1", "n-1": "lg-2" },
        edges: [],
        total_items: 10,
        total_edges: 4,
      },
    });

    expect(
      screen.getByText(
        "Creating the plan stopped at item 3 of 10. 2 items exist. Resume to finish; nothing is created twice.",
      ),
    ).toBeTruthy();
  });

  it("keeps the notice in a persistent region, not only a toast", () => {
    const { container } = renderReview(failed);

    expect(container.textContent).toContain("Resume to finish");
  });

  it("is deliberately NOT dismissible", () => {
    // "Dismissing a half-commit reads as 'the plan was created', the most
    // expensive wrong belief this surface can produce."
    const { container } = renderReview(failed);

    const region = container.querySelector("[data-testid='plan-commit-failure']");
    expect(region).not.toBeNull();
    expect(within(region as HTMLElement).queryByRole("button", { name: /dismiss|close/i })).toBeNull();
  });

  it("offers Resume commit", async () => {
    const user = userEvent.setup();
    const { onResume } = renderReview(failed);

    await user.click(screen.getByRole("button", { name: "Resume commit" }));

    expect(onResume).toHaveBeenCalledTimes(1);
  });

  it("lists every created external id from the ledger", () => {
    renderReview({
      ...failed,
      ledger: {
        items: { "n-0": "lg-carry-product-11", "n-1": "lg-carry-product-12" },
        edges: [],
        total_items: 10,
        total_edges: 4,
      },
    });

    expect(screen.getByText(/lg-carry-product-11/)).toBeTruthy();
    expect(screen.getByText(/lg-carry-product-12/)).toBeTruthy();
  });

  it("keeps the table's rows and the operator's filter through the failure", async () => {
    const user = userEvent.setup();
    const { rerender } = renderReview({
      items: [
        item("home", { workspace_slug: "loregarden", title: "Home item" }),
        item("away", { workspace_slug: "tinkercg", title: "Away item" }),
      ],
    });
    await user.selectOptions(screen.getByLabelText(/Workspace/i), "tinkercg");

    rerender(
      <TicketStudioPlanReview
        items={[
          item("home", { workspace_slug: "loregarden", title: "Home item" }),
          item("away", { workspace_slug: "tinkercg", title: "Away item" }),
        ]}
        documents={[]}
        planWorkspaces={[...PLAN_WORKSPACES]}
        commitState="error"
        ledger={LEDGER_MID_COMMIT}
        error={new Error("the commit failed")}
        onToggleInclude={jest.fn()}
        onOpenItem={jest.fn()}
        onCommit={jest.fn()}
        onResume={jest.fn()}
      />,
    );

    expect(screen.queryByText("Home item")).toBeNull();
    expect(screen.getByText("Away item")).toBeTruthy();
  });
});

// --- UI-STATE-INFLIGHT -------------------------------------------------------------

describe("in flight", () => {
  const inFlight = {
    commitState: "pending" as const,
    ledger: LEDGER_MID_COMMIT,
    items: [item("a", { title: "A row" })],
  };

  it("disables the Create button and counts on it", () => {
    renderReview(inFlight);

    const button = screen.getByRole("button", { name: "Creating… 60 / 129" });
    expect(button).toBeDisabled();
  });

  it("reads the persistent region's counts off the ledger, verbatim", () => {
    renderReview(inFlight);

    expect(
      screen.getByText(
        "Creating… 60 / 129 items, 0 / 236 edges. Leave this open; it resumes if it stops.",
      ),
    ).toBeTruthy();
  });

  it("counts edges as they land too, not only items", () => {
    renderReview({
      ...inFlight,
      ledger: { ...LEDGER_MID_COMMIT, edges: ["dep:a>b", "dep:b>c"] },
    });

    expect(
      screen.getByText(
        "Creating… 60 / 129 items, 2 / 236 edges. Leave this open; it resumes if it stops.",
      ),
    ).toBeTruthy();
  });

  it("shows no percentage bar", () => {
    const { container } = renderReview(inFlight);

    expect(container.querySelector("progress, [role='progressbar']")).toBeNull();
    expect(container.textContent).not.toMatch(/\d+%/);
  });

  it("offers no Stop", () => {
    renderReview(inFlight);

    expect(screen.queryByRole("button", { name: /stop/i })).toBeNull();
  });

  it("makes the table read-only — checkboxes and row buttons disabled", () => {
    renderReview(inFlight);

    expect(screen.getByRole("checkbox", { name: "Include A row" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Open A row" })).toBeDisabled();
  });

  it("does not fire a second commit on a second click of the disabled button", async () => {
    const user = userEvent.setup();
    const { onCommit } = renderReview(inFlight);

    await user.click(screen.getByRole("button", { name: /^Creating…/ }));

    expect(onCommit).not.toHaveBeenCalled();
  });

  it("keeps the filter bar live, so the operator can watch one workspace", async () => {
    const user = userEvent.setup();
    renderReview({
      ...inFlight,
      items: [
        item("home", { workspace_slug: "loregarden", title: "Home item" }),
        item("away", { workspace_slug: "tinkercg", title: "Away item" }),
      ],
    });

    const picker = screen.getByLabelText(/Workspace/i);
    expect(picker).not.toBeDisabled();
    await user.selectOptions(picker, "tinkercg");

    expect(screen.queryByText("Home item")).toBeNull();
  });
});

// --- UI-STATE-KEYBOARD-AND-MOTION ----------------------------------------------------

describe("keyboard", () => {
  it("reaches the table from the filter bar by Tab", async () => {
    const user = userEvent.setup();
    renderReview({ items: [item("a", { title: "A row" })] });

    screen.getByLabelText(/Workspace/i).focus();
    await user.tab();

    const focusPath: string[] = [];
    for (let step = 0; step < 12; step += 1) {
      focusPath.push(document.activeElement?.getAttribute("aria-label") ?? "");
      if (focusPath.includes("Open A row")) break;
      await user.tab();
    }

    expect(focusPath).toContain("Open A row");
  });

  it("does not stop on a group header row", async () => {
    const user = userEvent.setup();
    const { container } = renderReview({ items: [item("a"), item("b")] });

    const header = container.querySelector("tr.plan-review-group");
    expect(header).not.toBeNull();
    expect(header?.querySelectorAll("button, a[href], [tabindex='0']")).toHaveLength(0);
    await user.tab();
    expect(header?.contains(document.activeElement)).toBe(false);
  });
});

describe("motion", () => {
  it("puts no transition, animation or stagger on any table row", () => {
    const { container } = renderReview({ items: [item("a"), item("b"), item("c")] });

    for (const row of Array.from(container.querySelectorAll("tbody tr"))) {
      const style = (row as HTMLElement).getAttribute("style") ?? "";
      expect(style).not.toMatch(/animation|transition|animationDelay/i);
      expect((row as HTMLElement).className).not.toMatch(/stagger|enter|fade|slide/);
    }
  });

  it("renders commit progress as text, with no animated bar", () => {
    const { container } = renderReview({
      commitState: "pending",
      ledger: LEDGER_MID_COMMIT,
      items: [item("a")],
    });

    expect(container.querySelector("[role='progressbar'], progress")).toBeNull();
    expect(screen.getByText(/Creating… 60 \/ 129 items/)).toBeTruthy();
  });
});
