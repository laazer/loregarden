/**
 * lg-carry-product-3298 — the Console workspace picker's loading, empty and
 * error states (criteria 6, 7, 8; the test file criterion 12 names).
 *
 * ## Why these are a jest test and not the gate
 *
 * `missingEmptyStateErrors` (.lefthook/scripts/ts_ux_states_check.cjs:373-424)
 * returns `[]` for a WHOLE FILE as soon as any `EMPTY_STATE_PATTERNS` regex
 * (:125-137) matches anywhere in it. So ANY `workspaces.length === 0` guard
 * silences this file whatever the words inside it say, and the gate can never
 * be evidence that the sentences are the decided ones. These assertions are.
 *
 * ## Stated limits
 *
 * This file pins the three states' copy, their class, their DOM position and
 * the one new focus stop. It says nothing about whether the sentences read
 * well to an operator — that is criterion 3, answered by a person looking at
 * the all-archived branch in a sandbox.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useQuery } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

import type { WorkspaceSummary } from "../../../api/types";
import { DashboardWorkspacesPane } from "../DashboardWorkspacesPane";

/** Criterion 6, verbatim. */
const EMPTY_NONE = "No workspaces yet. Add one to point loregarden at a repo.";
const EMPTY_ARCHIVED = "Every workspace is archived. Restore one on the Workspaces page, or add another.";
/** Criterion 7, verbatim — an ellipsis character, not three dots. */
const LOADING = "Loading workspaces…";
/** Criterion 8, verbatim. */
const ERROR = "Could not load workspaces.";

const ALL_SENTENCES = [EMPTY_NONE, EMPTY_ARCHIVED, LOADING, ERROR];

function workspace(slug: string): WorkspaceSummary {
  return {
    id: `id-${slug}`,
    slug,
    name: slug === "loregarden" ? "Loregarden" : slug,
    repo_path: `/repos/${slug}`,
    repo_root: `/repos/${slug}`,
    repo_exists: true,
    repo_state: "repository",
    ticket_count: 3285,
    blocked_count: 0,
    workflow_template_slug: "tdd",
    archived_at: null,
    cli_adapter: "claude",
    claude_model: "",
    cursor_model: "",
    lmstudio_base_url: "",
    lmstudio_model: "",
  };
}

/**
 * Criterion 7's prop does not exist on the pane yet, so the JSX below would not
 * typecheck against today's signature. The pane is named through its own
 * parameter type intersected with that prop: once implement adds it the
 * intersection is a no-op and this alias keeps describing the real signature —
 * nothing here declares behaviour the component is not expected to have.
 */
type PaneLoadState = "pending" | "error" | "ready";
type PaneProps = Parameters<typeof DashboardWorkspacesPane>[0] & { loadState: PaneLoadState };
const Pane = DashboardWorkspacesPane as (props: PaneProps) => ReturnType<typeof DashboardWorkspacesPane>;

type PaneCase = {
  loadState: PaneLoadState;
  workspaces?: WorkspaceSummary[];
  archivedCount?: number;
  selected?: string;
};

/**
 * Renders the pane with a live `["workspaces"]` observer beside it, so "Try
 * again" is checked against a real TanStack query rather than a spy on the
 * pane's own query client: both `refetchQueries` and `invalidateQueries` reach
 * an ACTIVE query, and in the Console the query is always active
 * (pages/Dashboard.tsx:96).
 */
function renderPane({ loadState, workspaces = [], archivedCount = 0, selected = "all" }: PaneCase) {
  const queryFn = jest.fn(async () => workspaces);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  function WorkspacesObserver() {
    useQuery({ queryKey: ["workspaces"], queryFn });
    return null;
  }

  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <WorkspacesObserver />
          {children}
        </MemoryRouter>
      </QueryClientProvider>
    );
  }

  const onAdd = jest.fn();
  const view = render(
    <Pane
      workspaces={workspaces}
      archivedCount={archivedCount}
      loadState={loadState}
      selected={selected}
      allTicketCount={0}
      workflowTemplates={undefined}
      fill
      hideDisabled={false}
      onSelect={jest.fn()}
      onAdd={onAdd}
      onHide={jest.fn()}
    />,
    { wrapper: Wrapper },
  );
  return { ...view, queryFn, onAdd };
}

/** The one sentence this state renders; every other decided sentence is gone. */
function expectOnlySentence(present: string) {
  expect(screen.getByText(present)).toBeInTheDocument();
  for (const other of ALL_SENTENCES.filter((s) => s !== present)) {
    expect(screen.queryByText(other)).not.toBeInTheDocument();
  }
}

describe("DashboardWorkspacesPane — the four states criterion 12 names", () => {
  it("loadState 'pending': the loading line, aria-busy, and neither empty sentence", () => {
    renderPane({ loadState: "pending" });

    expectOnlySentence(LOADING);
    expect(screen.getByText(LOADING)).toHaveAttribute("aria-busy", "true");
    // Criterion 8: "Try again" belongs to the error state alone.
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("loadState 'error' with no cached data: the error line and 'Try again', never an empty sentence", () => {
    renderPane({ loadState: "error" });

    expectOnlySentence(ERROR);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("loadState 'ready', no workspaces, archivedCount 0: the 'no workspaces yet' sentence alone", () => {
    renderPane({ loadState: "ready", workspaces: [], archivedCount: 0 });

    expectOnlySentence(EMPTY_NONE);
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    // Criterion 6: with nothing archived the archived route is not offered.
    expect(screen.queryByText(/archived — manage on the Workspaces page/)).not.toBeInTheDocument();
  });

  it("loadState 'ready', no workspaces, archivedCount 13: the archived sentence, and 'No workspaces yet' nowhere", () => {
    renderPane({ loadState: "ready", workspaces: [], archivedCount: 13 });

    expectOnlySentence(EMPTY_ARCHIVED);
    // Criterion 6 says this in its own right: the words are FALSE when 13 rows
    // exist and are merely archived, so a substring match must find nothing.
    expect(screen.queryByText(/No workspaces yet/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    // Criterion 6: the archived Link still renders below it as the restore route.
    expect(screen.getByText("13 archived — manage on the Workspaces page")).toBeInTheDocument();
  });
});

describe("DashboardWorkspacesPane — mutations the four renders alone would survive", () => {
  // Kills: an empty state keyed on `workspaces.length === 0` alone, which would
  // render the archived sentence for every archivedCount > 0 whether or not the
  // rows are there. Criterion 6's branches are reached only with zero rows.
  it("with rows, no state sentence appears at all — even with workspaces archived too", () => {
    renderPane({ loadState: "ready", workspaces: [workspace("loregarden")], archivedCount: 6 });

    for (const sentence of ALL_SENTENCES) {
      expect(screen.queryByText(sentence)).not.toBeInTheDocument();
    }
    expect(screen.getByRole("button", { name: /Loregarden/ })).toBeInTheDocument();
  });

  // Kills: `archivedCount >= 13` / `archivedCount > 1` / a hardcoded 13 read
  // off criterion 12's fixture. Criterion 6's boundary is `> 0`, and one
  // archived workspace is the smallest case on the archived side of it.
  it("archivedCount 1 is already the archived branch, not the 'no workspaces yet' one", () => {
    renderPane({ loadState: "ready", workspaces: [], archivedCount: 1 });

    expectOnlySentence(EMPTY_ARCHIVED);
  });

  // Kills: the same sentences rendered in a new class, an inline style, or a
  // <p>. Criteria 6 and 7 name `.empty-tree` and no new CSS and no inline
  // style, so that the theme and type gates stay clear on the added lines.
  it.each([
    ["pending" as const, LOADING],
    ["error" as const, ERROR],
  ])("loadState '%s' renders its line as a bare .empty-tree div", (loadState, sentence) => {
    renderPane({ loadState });

    const line = screen.getByText(sentence);
    expect(line.tagName).toBe("DIV");
    expect(line).toHaveClass("empty-tree");
    expect(line.getAttribute("style")).toBeNull();
  });

  it.each([
    [0, EMPTY_NONE],
    [13, EMPTY_ARCHIVED],
  ])("loadState 'ready' with archivedCount %i renders its line as a bare .empty-tree div", (archivedCount, sentence) => {
    renderPane({ loadState: "ready", workspaces: [], archivedCount });

    const line = screen.getByText(sentence);
    expect(line.tagName).toBe("DIV");
    expect(line).toHaveClass("empty-tree");
    expect(line.getAttribute("style")).toBeNull();
  });

  // Kills: the sentence rendered outside the list, or above "All workspaces".
  // Criterion 6: "Both sit inside .scroll-list after the 'All workspaces'
  // button", which is also what makes criterion 10's tab order true.
  it.each([
    [0, EMPTY_NONE],
    [13, EMPTY_ARCHIVED],
  ])("the archivedCount %i sentence sits inside .scroll-list, after 'All workspaces'", (archivedCount, sentence) => {
    const { container } = renderPane({ loadState: "ready", workspaces: [], archivedCount });

    const list = container.querySelector(".scroll-list")!;
    const line = screen.getByText(sentence);
    const all = screen.getByRole("button", { name: /All workspaces/ });
    expect(list).toContainElement(line);
    expect(all.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  // Kills: an empty state that grows its own "Add workspace" button. Criterion
  // 9 — the action it names is the header's existing one and there is no second
  // way in. Criterion 4's NOTE: that button's accessible name is "+ Add";
  // `title="Add workspace"` is a fallback and never becomes the name here.
  it("the empty state adds no second way in — '+ Add' is the pane's only add control", async () => {
    const { onAdd } = renderPane({ loadState: "ready", workspaces: [], archivedCount: 0 });

    expect(screen.queryByRole("button", { name: "Add workspace" })).not.toBeInTheDocument();
    const adds = screen.getAllByRole("button", { name: /add/i });
    expect(adds).toHaveLength(1);
    expect(adds[0]).toHaveTextContent("+ Add");

    await userEvent.click(adds[0]);
    expect(onAdd).toHaveBeenCalledTimes(1);
  });

  // Kills: a "Try again" that only clears local state, or refetches the wrong
  // key. Criterion 8 — it refetches the ["workspaces"] query. Checked against a
  // real active query, not a spy on the pane's client.
  it("'Try again' refetches the ['workspaces'] query", async () => {
    const { queryFn } = renderPane({ loadState: "error" });
    await waitFor(() => expect(queryFn).toHaveBeenCalledTimes(1));

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2));
  });

  // Kills: the error branch returning early and taking the rows with it.
  // Criterion 8 scopes the error LINE to "with no cached data"; a refetch that
  // fails while rows are on screen must not blank the pane, and must never
  // print an empty sentence over data that exists.
  it("loadState 'error' with rows still on screen keeps the rows and prints no empty sentence", () => {
    renderPane({ loadState: "error", workspaces: [workspace("loregarden")], archivedCount: 0 });

    expect(screen.getByRole("button", { name: /Loregarden/ })).toBeInTheDocument();
    expect(screen.queryByText(EMPTY_NONE)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_ARCHIVED)).not.toBeInTheDocument();
  });

  // Kills: a spinner or a disabled control added to the pane. Criterion 9 —
  // nothing in the pane is in flight and nothing in it is disabled; the Add
  // modal owns its own submitting state.
  it("no state disables a control in the pane", () => {
    for (const loadState of ["pending", "error", "ready"] as const) {
      const { unmount } = renderPane({ loadState, workspaces: [], archivedCount: 0 });
      for (const button of screen.getAllByRole("button")) {
        expect(button).not.toBeDisabled();
      }
      unmount();
    }
  });
});
