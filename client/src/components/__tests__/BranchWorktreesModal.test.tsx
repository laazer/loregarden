import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { BranchWorktreesModal } from "../BranchWorktreesModal";
import { removeBranchWorktree, type BranchTriageEntry } from "../../lib/branchTriageApi";
import { pushToast } from "../../state/toastStore";

/**
 * lg-external-harness-1026 — the single-worktree delete, once the gate can
 * refuse it.
 *
 * The operator's question here is the same one the bulk modal answers, asked
 * about one checkout: *can I delete this, and if not, what do I do first?*
 * Reporting only that the delete failed answers half of it.
 */

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"),
  useNavigate: () => mockNavigate,
}));

jest.mock("../../state/toastStore", () => ({
  ...jest.requireActual("../../state/toastStore"),
  pushToast: jest.fn(),
}));

jest.mock("../../lib/branchTriageApi", () => ({
  ...jest.requireActual("../../lib/branchTriageApi"),
  removeBranchWorktree: jest.fn(),
}));

const mockRemove = removeBranchWorktree as jest.MockedFunction<typeof removeBranchWorktree>;

const PATH_ONE = "/repo/.worktrees/tree-one";
const PATH_TWO = "/repo/.worktrees/tree-two";
const PARKED = "/repo/.worktrees-releasing/3f1c8a92";
/** Live-max checkout path, 2026-10-24. Interpolated into 1414's RESTORED sentence. */
const RESTORED_PATH =
  "/Users/jacobbrandt/workspace/.worktrees/ticket-loregarden-blob-procedural-sdf-4-8e77a3e8";
const WRITE_A_RECEIPT =
  "Land the branch or publish the tree — those are the two things that write the receipt this delete needs.";

function restoredSentence(path: string) {
  return (
    `The directory is still at ${path} and is still owned, but part of it may be gone ` +
    `and git no longer lists it as a worktree — delete it again, or remove the directory by hand.`
  );
}

type WorktreeOverride = Partial<BranchTriageEntry["worktrees"][number]>;

/**
 * lg-carry-product-3031: every checkout row now carries the two stored fields
 * from the `worktrees` table. They are "" on 939 of the 958 live rows (98%),
 * which is why that is the default here rather than something to opt out of.
 */
function branchWith(
  paths: string[] = [PATH_ONE],
  linked: BranchTriageEntry["linked_tickets"] = [],
  overrides: Record<string, WorktreeOverride> = {},
): BranchTriageEntry {
  return {
    name: "feature/x",
    is_current: false,
    is_base: false,
    squash_merged: false,
    commits_only_here: 0,
    ahead: 2,
    behind: 0,
    dirty: false,
    upstream: null,
    diff_options: [],
    worktrees: paths.map((path) => ({
      path,
      label: path,
      dirty: false,
      is_primary: false,
      unresolved_reason: "",
      parked_at: "",
      ...(overrides[path] ?? {}),
    })),
    linked_tickets: linked,
    last_commit: { date: new Date().toISOString(), message: "work" },
    issues: [],
    pr: null,
  };
}

function removed(path: string) {
  return {
    branch: "feature/x",
    removed_path: path,
    outcome: "deleted" as const,
    reason: "",
    detail: "",
    parked_path: "",
  };
}

function refused(path: string, reason = "no_receipt") {
  return {
    branch: "feature/x",
    removed_path: path,
    outcome: "refused" as const,
    reason,
    detail: "Nothing was deleted. Land the branch or publish the tree first.",
    parked_path: "",
  };
}

function parkedResult(path: string) {
  return {
    branch: "feature/x",
    removed_path: path,
    outcome: "parked" as const,
    reason: "cleanup_failed",
    detail: `Nothing was deleted. The checkout is parked at ${PARKED} and still owned.`,
    parked_path: PARKED,
  };
}

function restoredResult(path: string) {
  return {
    branch: "feature/x",
    removed_path: path,
    outcome: "refused" as const,
    reason: "cleanup_failed",
    detail: restoredSentence(path),
    parked_path: "",
  };
}

function renderModal(branch: BranchTriageEntry) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = jest.fn();
  render(
    <QueryClientProvider client={qc}>
      <BranchWorktreesModal open branch={branch} workspaceSlug="demo" onClose={onClose} />
    </QueryClientProvider>,
  );
  return { onClose };
}

function deleteRow(index = 0) {
  fireEvent.click(screen.getAllByRole("button", { name: /^Delete/ })[index]);
}

function refusalBlock(): HTMLElement | null {
  return document.querySelector(".branch-cleanup-refusals");
}

function refusalHeading(): HTMLElement | null {
  return document.querySelector(".branch-cleanup-refusals .modal-section-title");
}

beforeEach(() => {
  mockRemove.mockReset();
  mockNavigate.mockReset();
  (pushToast as jest.Mock).mockReset();
  mockRemove.mockResolvedValue(removed(PATH_ONE));
  jest.spyOn(window, "confirm").mockReturnValue(true);
});

afterEach(() => {
  jest.restoreAllMocks();
});

// --- AC22 / AC25 ----------------------------------------------------------

test("a refused removal renders amber and leaves the worktree in the list", async () => {
  mockRemove.mockResolvedValue(refused(PATH_ONE));
  renderModal(branchWith());

  deleteRow();

  await waitFor(() => expect(refusalBlock()).toBeInTheDocument());
  expect(document.querySelector(".branch-triage-delete-error")).not.toBeInTheDocument();
  // AC27: the list's own empty state must not be pressed into reporting this.
  // A refused removal leaves the worktree in the list, which is the point.
  //
  // Asserted on the row rather than on a unique `getByText`: AC23 requires the
  // refusal to render that same path in its own selectable `<code>` (pinned
  // below), so the path is deliberately on screen twice and a uniqueness query
  // would be asserting the opposite of the criterion next to it.
  expect(document.querySelectorAll(".branch-worktrees-row")).toHaveLength(1);
  expect(screen.getAllByText(PATH_ONE).length).toBeGreaterThan(0);
  expect(
    screen.queryByText("No worktrees are checked out for this branch."),
  ).not.toBeInTheDocument();
});

test("a transport failure keeps the red error block", async () => {
  mockRemove.mockRejectedValue(new Error("Network request failed"));
  renderModal(branchWith());

  deleteRow();

  await waitFor(() =>
    expect(document.querySelector(".branch-triage-delete-error")).toBeInTheDocument(),
  );
  expect(refusalBlock()).not.toBeInTheDocument();
});

test("a parked outcome is red, names the path in a code element, and raises a toast", async () => {
  mockRemove.mockResolvedValue(parkedResult(PATH_ONE));
  renderModal(branchWith());

  deleteRow();

  await waitFor(() =>
    expect(document.querySelector(".branch-triage-delete-error")).toBeInTheDocument(),
  );
  expect([...document.querySelectorAll("code")].map((n) => n.textContent)).toContain(PARKED);
  expect(JSON.stringify((pushToast as jest.Mock).mock.calls)).toContain(PARKED);
});

// --- AC23 -----------------------------------------------------------------

test("a refusal ends in a named control when the branch has a linked ticket", async () => {
  mockRemove.mockResolvedValue(refused(PATH_ONE));
  renderModal(
    branchWith(
      [PATH_ONE],
      [{ id: "uuid-lg-demo-9", external_id: "lg-demo-9", title: "t", state: "in_progress" }],
    ),
  );

  deleteRow();

  const open = await screen.findByRole("button", { name: "Open lg-demo-9" });
  fireEvent.click(open);
  expect(mockNavigate).toHaveBeenCalledWith(expect.stringContaining("uuid-lg-demo-9"));
});

test("with no linked ticket the copy names landing and publishing, and the path is selectable", async () => {
  mockRemove.mockResolvedValue(refused(PATH_ONE));
  renderModal(branchWith());

  deleteRow();

  const block = await waitFor(() => {
    const found = refusalBlock();
    expect(found).toBeInTheDocument();
    return found!;
  });
  expect(block.textContent?.toLowerCase()).toContain("land");
  expect(block.textContent?.toLowerCase()).toContain("publish");
  expect([...block.querySelectorAll("code")].map((n) => n.textContent)).toContain(PATH_ONE);
});

// --- AC28 -----------------------------------------------------------------

test("every row's Delete is disabled while any one removal is pending", async () => {
  const pending: { settle?: (value: unknown) => void } = {};
  mockRemove.mockImplementation(
    () => new Promise((resolve) => { pending.settle = resolve; }) as never,
  );
  renderModal(branchWith([PATH_ONE, PATH_TWO]));

  deleteRow(0);

  await waitFor(() => {
    for (const button of screen.getAllByRole("button", { name: /^(Delete|Deleting)/ })) {
      expect(button).toBeDisabled();
    }
  });
  pending.settle?.(removed(PATH_ONE));
});

// --- AC29 / AC30 ----------------------------------------------------------

test("the refusal is announced without stealing focus and does not animate in", async () => {
  mockRemove.mockResolvedValue(refused(PATH_ONE));
  renderModal(branchWith());
  const button = screen.getAllByRole("button", { name: /^Delete/ })[0];
  button.focus();

  fireEvent.click(button);

  const block = await waitFor(() => {
    const found = refusalBlock();
    expect(found).toBeInTheDocument();
    return found!;
  });
  expect(block).toHaveAttribute("role", "status");
  expect(block).toHaveAttribute("aria-live", "polite");
  expect(document.activeElement).toBe(button);
  expect(block.style.animation).toBe("");
});

// --- AC27 -----------------------------------------------------------------

test("a successful removal shows no refusal block", async () => {
  renderModal(branchWith());

  deleteRow();

  await waitFor(() => expect(mockRemove).toHaveBeenCalled());
  expect(refusalBlock()).not.toBeInTheDocument();
});

test.each([
  ["refused", refused(PATH_ONE)],
  ["parked", parkedResult(PATH_ONE)],
])("focus returns to the pressed row Delete after a %s removal", async (_outcome, answer) => {
  // Every row's Delete is disabled while any removal is pending (AC28), so a
  // browser blurs the one that was pressed. jsdom does not, so the blur here
  // is that step; what is asserted is that focus comes back to the same
  // control rather than landing on the document body.
  const pending: { settle?: (value: unknown) => void } = {};
  mockRemove.mockImplementation(
    () => new Promise((resolve) => { pending.settle = resolve; }) as never,
  );
  renderModal(branchWith([PATH_ONE, PATH_TWO]));
  const row = screen.getAllByRole("button", { name: /^Delete/ })[0];
  row.focus();

  fireEvent.click(row);
  await waitFor(() => expect(row).toBeDisabled());
  blurAsABrowserWould();
  expect(document.activeElement).toBe(document.body);

  pending.settle?.(answer);

  await waitFor(() => expect(row).toBeEnabled());
  expect(document.activeElement).toBe(row);
});

/**
 * jsdom keeps focus on a button that goes `disabled`; a browser blurs it, and
 * that blur is the whole reason AC29's focus clause was false on the real
 * surface. Moving focus to the body is that step, written out.
 */
function blurAsABrowserWould() {
  document.body.setAttribute("tabindex", "-1");
  document.body.focus();
}

const linkedTicket: BranchTriageEntry["linked_tickets"] = [
  { id: "uuid-lg-demo-9", external_id: "lg-demo-9", title: "t", state: "in_progress" },
];

// --- lg-external-harness-1415 / R-TOAST, R-ROW, R-HEADING -----------------

test("a restored cleanup_failed 200 is amber, does not toast, and the heading drops the tail", async () => {
  expect(RESTORED_PATH).toHaveLength(88);
  mockRemove.mockResolvedValue(restoredResult(RESTORED_PATH));
  renderModal(branchWith([RESTORED_PATH], linkedTicket));

  deleteRow();

  const block = await waitFor(() => {
    const found = refusalBlock();
    expect(found).toBeInTheDocument();
    return found!;
  });
  expect(document.querySelector(".branch-triage-delete-error")).not.toBeInTheDocument();
  expect(block).toHaveAttribute("role", "status");
  expect(block).toHaveAttribute("aria-live", "polite");
  expect(pushToast).not.toHaveBeenCalled();
  expect(block.querySelector(".branch-cleanup-refusal-parked-label")).not.toBeInTheDocument();
  const heading = refusalHeading();
  expect(heading).toBeInTheDocument();
  expect(heading!.textContent?.replace(/\s+/g, " ").trim()).toBe("1 worktree(s) refused");
  expect(heading!.textContent).not.toMatch(/nothing was deleted/i);
  expect(block.textContent).toContain(restoredSentence(RESTORED_PATH));
  expect(screen.queryByRole("button", { name: "Open lg-demo-9" })).not.toBeInTheDocument();
  expect(block.textContent).not.toContain(WRITE_A_RECEIPT);
  expect(block.textContent).not.toContain("Land the branch");
  expect(block.textContent).not.toContain("publish the tree");
  expect(screen.queryByRole("button", { name: /^Retry$/i })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Delete$/ })).toBeEnabled();
  expect(screen.queryByRole("button", { name: /Deleting/ })).not.toBeInTheDocument();
});

test("a parked cleanup_failed 200 with a linked ticket does not end in Open <ticket>", async () => {
  mockRemove.mockResolvedValue(parkedResult(PATH_ONE));
  renderModal(branchWith([PATH_ONE], linkedTicket));

  deleteRow();

  await waitFor(() =>
    expect(document.querySelector(".branch-triage-delete-error")).toBeInTheDocument(),
  );
  expect(screen.queryByRole("button", { name: "Open lg-demo-9" })).not.toBeInTheDocument();
  expect(document.body.textContent).not.toContain(WRITE_A_RECEIPT);
});

test("a restored cleanup_failed 200 with no linked ticket does not end in WRITE_A_RECEIPT", async () => {
  // Kill (d) no-ticket half: designer pinned Open-absent with a ticket. HEAD
  // always appends WRITE_A_RECEIPT when ticket is null, which is the false
  // receipt-gate ending AC8 removes.
  mockRemove.mockResolvedValue(restoredResult(RESTORED_PATH));
  renderModal(branchWith([RESTORED_PATH]));

  deleteRow();

  const block = await waitFor(() => {
    const found = refusalBlock();
    expect(found).toBeInTheDocument();
    return found!;
  });
  expect(block.textContent).toContain(restoredSentence(RESTORED_PATH));
  expect(block.textContent).not.toContain(WRITE_A_RECEIPT);
  expect(screen.queryByRole("button", { name: /^Open / })).not.toBeInTheDocument();
  const details = [...block.querySelectorAll(".branch-cleanup-refusal-detail")].map(
    (node) => node.textContent,
  );
  expect(details.filter((text) => text === WRITE_A_RECEIPT)).toHaveLength(0);
});

/**
 * `.branch-worktrees-info` is the horizontal case of lg-milestone-that-2215:
 * `min-width: 0; overflow-x: auto` on a row holding a full checkout path. The
 * live-max path is 94 characters of mono, so it clips on every realistic
 * window — and the row's `Delete` button sits OUTSIDE the clipping box, so
 * nothing in it could take the focus the arrow keys scroll sideways from.
 */
describe("the worktree path's keyboard path", () => {
  // UI-8: one stop reads path, dirty/clean AND the reason, so the label says so.
  const regionName = (path: string) =>
    `Path, state and why the worktree at ${path} is still on disk`;

  it("is a tab stop that steps on to that row's Delete — AC3", async () => {
    renderModal(branchWith([RESTORED_PATH]));

    const info = screen.getByRole("group", { name: regionName(RESTORED_PATH) });
    expect(info).toHaveAttribute("tabindex", "0");
    expect(info).toHaveClass("scroll-focus-ring");

    // `Delete` FOLLOWS the info box in its row, so Tab forward is the step
    // this surface offers, and it is the action the path leads to.
    info.focus();
    await userEvent.tab();
    expect(screen.getAllByRole("button", { name: /^Delete/ })[0]).toHaveFocus();
  });

  it("renders no labelled box when the branch has no worktrees — AC8", () => {
    renderModal(branchWith([]));

    // Zero rows means the list is replaced by one line in its place, so there
    // is no named region with nothing behind it.
    expect(screen.queryByRole("group", { name: regionName(RESTORED_PATH) })).toBeNull();
    expect(screen.getByText("No worktrees are checked out for this branch.")).toBeInTheDocument();
  });

  it("lets Escape from inside the box still close the dialog — AC9", () => {
    const { onClose } = renderModal(branchWith([RESTORED_PATH]));

    const info = screen.getByRole("group", { name: regionName(RESTORED_PATH) });
    info.focus();
    fireEvent.keyDown(info, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});

// ===========================================================================
// lg-carry-product-3031 — UI-1 … UI-9: why a checkout is still on disk.
//
// The question (UI-1, mode = operate): *why is this directory still on disk,
// and what would make it go?* — answered on the row BEFORE Delete is pressed,
// from `unresolved_reason` and `parked_at` on the branch-triage snapshot the
// modal is already handed as its `branch` prop.
// ===========================================================================

/**
 * The writer's own sentences, built from `_INTACT_REFUSAL` and `_REASON_CLAUSE`
 * (server/loregarden/services/worktree_lifecycle.py:478,521) against this
 * file's live-max checkout path — not invented copy.
 *
 * Live, read-only 2026-12-15: 19 of 958 `worktrees` rows carry a reason and
 * they run 170–338 characters (9 at 170–173, 10 at 310–338). The short one
 * here lands one character under that band only because its clause is
 * interpolated against this file's own path rather than the live row's.
 */
const STORED_NOTHING_COMMITTED =
  `Nothing was deleted: ${RESTORED_PATH} is still owned — ` +
  `its branch holds nothing its base does not.`;
const STORED_NO_RECEIPT =
  `Nothing was deleted: ${RESTORED_PATH} is still owned — ` +
  `nothing on record says its work finished — land the branch, or publish the tree, ` +
  `and the next sweep will take it.`;
/** 0 of 958 live rows carry `parked_at`, so every row below using it is HAND-BUILT. */
const STORED_PARKED_AT = "/repo/.worktrees-releasing/3f1c8a92";

const linked9: BranchTriageEntry["linked_tickets"] = [
  { id: "uuid-lg-demo-9", external_id: "lg-demo-9", title: "t", state: "done" },
];

function withReason(path: string, unresolved_reason: string, parked_at = "") {
  return { [path]: { unresolved_reason, parked_at } };
}

function rowGroup(path: string): HTMLElement {
  return screen.getByRole("group", {
    name: `Path, state and why the worktree at ${path} is still on disk`,
  });
}

function reasonLine(path: string): HTMLElement | null {
  return rowGroup(path).querySelector(".branch-cleanup-refusal-detail");
}

describe("the standing keep-reason on a checkout row", () => {
  it("renders the stored sentence with no Delete pressed — UI-1 / UI-9", () => {
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    // Nothing was clicked and nothing was fetched: the reason paints with the row.
    expect(mockRemove).not.toHaveBeenCalled();
    expect(screen.getByText(STORED_NO_RECEIPT)).toBeInTheDocument();
    expect(STORED_NO_RECEIPT.length).toBeGreaterThanOrEqual(169);
    expect(STORED_NO_RECEIPT.length).toBeLessThanOrEqual(338);
  });

  it("renders it VERBATIM, prefix and all, and does not clamp it — UI-5", () => {
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    const line = reasonLine(RESTORED_PATH);
    expect(line).not.toBeNull();
    // The sentence repeats the path the row already shows. Stripping that
    // prefix would be a second parser for the writer's vocabulary (UI-5), so
    // the whole string is asserted, prefix included.
    expect(line!.textContent).toBe(STORED_NO_RECEIPT);
    expect(line!.textContent).toContain(`Nothing was deleted: ${RESTORED_PATH} is still owned`);
    expect(line!.style.webkitLineClamp).toBe("");
    expect(line!.style.textOverflow).toBe("");
    expect(line!.textContent).not.toMatch(/…|\.\.\.$/);
  });

  it("derives no premise key from the sentence — UI-5", () => {
    renderModal(
      branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NOTHING_COMMITTED)),
    );

    // The enum-backed key stays on the LIVE refusal payload
    // (`checkout_release._reason_key`), rendered by BranchRefusalBlock's
    // heading. No key is stored on the `worktrees` row, so a key on screen
    // here could only have been parsed out of the sentence.
    const group = rowGroup(RESTORED_PATH);
    expect(group.textContent).not.toMatch(/nothing_committed|no_receipt|claimant_live/);
    expect(refusalBlock()).not.toBeInTheDocument();
  });

  it("sits inside the row's own focusable group, below the path and the chip — UI-4", () => {
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    const group = rowGroup(RESTORED_PATH);
    expect(group).toHaveClass("branch-worktrees-info");
    const line = reasonLine(RESTORED_PATH);
    expect(line).not.toBeNull();
    // Order within the group: <code>path</code>, the dirty/clean chip, then the
    // reason on its own line. `compareDocumentPosition` reads the real order
    // rather than trusting the source.
    const chip = group.querySelector(".branch-worktrees-status")!;
    expect(chip.compareDocumentPosition(line!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const code = group.querySelector("code")!;
    expect(code.compareDocumentPosition(line!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("is never louder than the row's Delete — UI-4", () => {
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    // `.branch-cleanup-refusal-detail` is --fs-small and muted, which is the
    // class the bulk modal already uses for the same sentence; a reason styled
    // by hand on the row is how the two drift apart.
    expect(reasonLine(RESTORED_PATH)).toHaveClass("branch-cleanup-refusal-detail");
  });

  /**
   * HAND-BUILT ROW. 0 of the 958 live `worktrees` rows carry `parked_at`
   * (read-only, 2026-12-15), so nothing in the live table exercises this and
   * the fixture is constructed. It is still the row that matters most: a
   * parked checkout's `parked_at` is the only record of where the bytes went.
   */
  it("renders a parked path above the reason, in the error tone — UI-4 / UI-9", () => {
    renderModal(
      branchWith(
        [RESTORED_PATH],
        [],
        withReason(RESTORED_PATH, STORED_NO_RECEIPT, STORED_PARKED_AT),
      ),
    );

    const group = rowGroup(RESTORED_PATH);
    const label = group.querySelector(".branch-cleanup-refusal-parked-label");
    expect(label).not.toBeNull();
    expect(label!.textContent).toBe("parked at");
    expect([...group.querySelectorAll("code")].map((n) => n.textContent)).toContain(
      STORED_PARKED_AT,
    );
    // ABOVE the reason: the path the bytes went to is read before why.
    const line = reasonLine(RESTORED_PATH)!;
    expect(label!.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("renders nothing at all where the reason is empty — UI-6", () => {
    renderModal(branchWith([PATH_ONE, PATH_TWO]));

    // 939 of 958 live rows (98%) carry no reason, so a "no reason recorded"
    // placeholder would be the normal state and would read as a defect. A path
    // git knows that the `worktrees` table does not lands here too.
    expect(reasonLine(PATH_ONE)).toBeNull();
    expect(reasonLine(PATH_TWO)).toBeNull();
    expect(document.body.textContent).not.toMatch(/no reason recorded|unknown reason|—\s*$/i);
    expect(document.querySelectorAll(".branch-cleanup-refusal-detail")).toHaveLength(0);
  });

  it("adds no loading state and keeps every control live — UI-6", () => {
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    expect(document.querySelector(".skeleton, [aria-busy='true']")).toBeNull();
    expect(screen.getByRole("button", { name: /^Delete$/ })).toBeEnabled();
    expect(screen.getByText(STORED_NO_RECEIPT)).toBeInTheDocument();
  });

  it("keeps the branch-with-no-checkouts copy verbatim — UI-6", () => {
    renderModal(branchWith([]));

    expect(screen.getByText("No worktrees are checked out for this branch.")).toBeInTheDocument();
    expect(document.querySelectorAll(".branch-cleanup-refusal-detail")).toHaveLength(0);
  });

  it("reads path, state and reason in one tab stop — UI-8", () => {
    renderModal(
      branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT, STORED_PARKED_AT)),
    );

    const group = rowGroup(RESTORED_PATH);
    expect(group).toHaveAttribute("tabindex", "0");
    expect(group.textContent).toContain(RESTORED_PATH);
    expect(group.textContent).toContain("clean");
    expect(group.textContent).toContain(STORED_NO_RECEIPT);
    expect(group.textContent).toContain(STORED_PARKED_AT);
  });

  it("gives the reason line no entrance — UI-8", () => {
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    // The line is present when the row paints; it is not a state change, and
    // BranchRefusalBlock already deliberately has no entrance for that reason.
    const line = reasonLine(RESTORED_PATH)!;
    expect(line.style.animation).toBe("");
    expect(line.style.transition).toBe("");
  });

  it("shows exactly one Open <external_id> under the list — UI-2", async () => {
    renderModal(
      branchWith(
        [RESTORED_PATH, PATH_TWO],
        linked9,
        withReason(RESTORED_PATH, STORED_NO_RECEIPT),
      ),
    );

    const opens = screen.getAllByRole("button", { name: "Open lg-demo-9" });
    expect(opens).toHaveLength(1);
    // Under the list, never inside a row: UI-2 says no second button on any row.
    for (const row of document.querySelectorAll(".branch-worktrees-row")) {
      expect(row.contains(opens[0])).toBe(false);
    }
    fireEvent.click(opens[0]);
    expect(mockNavigate).toHaveBeenCalledWith(expect.stringContaining("uuid-lg-demo-9"));
  });

  it("shows the receipt sentence once where the branch has no ticket — UI-2", () => {
    renderModal(
      branchWith([RESTORED_PATH, PATH_TWO], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)),
    );

    const copies = screen.getAllByText(WRITE_A_RECEIPT);
    expect(copies).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /^Open / })).not.toBeInTheDocument();
  });

  it("renders the one exported copy of that sentence, not a second literal — UI-2", () => {
    // `client/src/components/__tests__/BranchCleanupModal.test.tsx:245` already
    // keeps its own copy for assertions; a third literal in the component is
    // what this pins out.
    // Read off the module rather than imported at the top: a static import of
    // a name that is still module-private would stop this file compiling, and
    // the gate at this stage boundary is the typecheck.
    const notices = jest.requireActual("../BranchRemovalNotices") as Record<string, unknown>;
    expect(notices.WRITE_A_RECEIPT).toBe(WRITE_A_RECEIPT);
  });

  it("offers neither ending where no row carries a reason — UI-2", () => {
    renderModal(branchWith([PATH_ONE, PATH_TWO], linked9));

    expect(screen.queryByRole("button", { name: /^Open / })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain(WRITE_A_RECEIPT);
  });

  it("keeps the standing reason on screen through a refused removal — UI-7", async () => {
    mockRemove.mockResolvedValue(refused(RESTORED_PATH, "nothing_committed"));
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    deleteRow();

    await waitFor(() => expect(refusalBlock()).toBeInTheDocument());
    // Never cleared optimistically: the row's reason is the snapshot's, and a
    // refusal does not change the snapshot.
    expect(reasonLine(RESTORED_PATH)!.textContent).toBe(STORED_NO_RECEIPT);
  });

  it("does not hide, grey or replace the reason while a removal is in flight — UI-7", async () => {
    const pending: { settle?: (value: unknown) => void } = {};
    mockRemove.mockImplementation(
      () => new Promise((resolve) => { pending.settle = resolve; }) as never,
    );
    renderModal(branchWith([RESTORED_PATH], [], withReason(RESTORED_PATH, STORED_NO_RECEIPT)));

    deleteRow();

    await waitFor(() => expect(screen.getByRole("button", { name: /Deleting/ })).toBeDisabled());
    expect(reasonLine(RESTORED_PATH)!.textContent).toBe(STORED_NO_RECEIPT);
    expect(reasonLine(RESTORED_PATH)!.style.opacity).toBe("");
    pending.settle?.(removed(RESTORED_PATH));
  });

  it("takes the widest real branch with no filter, grouping, disclosure or cap — UI-3", () => {
    // The widest branch in the live table has 3 checkout rows (919 have 1, 15
    // have 2, 3 have 3), and each of the 19 rows carrying a reason sits on a
    // DISTINCT branch — so at most one reason shows at a time and the modal
    // stays the existing <ul> in git's own order.
    const paths = [RESTORED_PATH, PATH_ONE, PATH_TWO];
    renderModal(branchWith(paths, [], withReason(PATH_ONE, STORED_NOTHING_COMMITTED)));

    const rows = [...document.querySelectorAll(".branch-worktrees-row code")];
    expect(rows.map((n) => n.textContent)).toEqual(paths);
    expect(document.querySelectorAll(".branch-cleanup-refusal-detail")).toHaveLength(1);
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
    expect(document.querySelector("details")).toBeNull();
    expect(document.body.textContent).not.toMatch(/show (all|more)|\+\d+ more/i);
  });
});
