/**
 * lg-carry-product-3304, AC5 / AC7 / AC8 / AC9 — a superseded block_decision says
 * so in the decided-approvals list.
 *
 * The server closes the card with `resolved_by='superseded'` and the requeue
 * reason in `response_json.ignored_reason`. Today `outcomeLabel()` renders every
 * `status='ignored'` row as the bare word "Ignored" — the 13 live superseded rows
 * read identically to the 95 an operator dismissed by hand — and the reason is not
 * carried into `ApprovalHistoryItem` at all, so it renders nowhere.
 *
 * Tone is not testable here: jsdom loads no stylesheet (index.css is `styleMock.ts`),
 * so `.approval-history-outcome--superseded` having a rule distinct from the
 * approved green and the rejected red is asserted in
 * `server/tests/test_superseded_decision_reason_surface.py`. What is testable here
 * is the label, the reason, the grouping, the single action and the five states.
 */
import { QueryClient } from "@tanstack/react-query";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import type { ApprovalHistoryItem } from "../../../api/chatTypes";
import { api } from "../../../api/client";
import { navigateToTicketTab } from "../../../lib/useAppNavigation";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { ApprovalHistoryList } from "../ApprovalHistoryList";

jest.mock("../../../api/client");
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToTicketTab: jest.fn(),
}));

const mockApi = api as jest.Mocked<typeof api>;

const TICKET = "ticket_1";

/**
 * `closed_reason` is the field AC6 adds to `ApprovalHistoryItem`. It is spelled
 * out here so this suite type-checks before the field lands — the mirror clause
 * ("declared in chatTypes.ts, not only on the server") is asserted in
 * `server/tests/test_superseded_decision_reason_surface.py`, because @swc/jest
 * strips types without checking them and no jest run can see a missing field.
 */
type Row = Partial<ApprovalHistoryItem> & { closed_reason?: string };

/** The live shape: the writer's own words, 65 characters, one of the measured lengths. */
const REASON = "Closed when 'verify' was requeued: the dispatch sanction shipped.";
/** The measured maximum is 473 characters, which is why AC7 asks for truncation. */
const LONG_REASON = `Closed when 'verify' was requeued: ${"the verify checkout was refused. ".repeat(13)}`;

function decided(overrides: Row = {}): ApprovalHistoryItem {
  return {
    id: "h1",
    title: "Decision needed — verify",
    kind: "block_decision",
    stage_key: "verify",
    stage_name: "Verify",
    status: "approved",
    resolved_by: "",
    resolved_at: "2026-12-16T06:09:45Z",
    ticket_id: TICKET,
    ticket_external_id: "lg-carry-product-828",
    closed_reason: "",
    ...overrides,
  } as ApprovalHistoryItem;
}

function superseded(overrides: Row = {}): ApprovalHistoryItem {
  return decided({ status: "ignored", resolved_by: "superseded", closed_reason: REASON, ...overrides });
}

function renderList(queryClient?: QueryClient) {
  const client = queryClient ?? new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...renderWithRouter(<ApprovalHistoryList ticketId={TICKET} />, { queryClient: client }),
  };
}

/** The outcome span of a row: the element AC5 is about, found by its own class. */
function outcome(row: HTMLElement): HTMLElement {
  const span = row.querySelector<HTMLElement>(".approval-history-outcome");
  if (!span) throw new Error("the row renders no .approval-history-outcome span");
  return span;
}

/** A promise this test settles, for the in-flight states D8 decides. */
function deferred() {
  let settle: (rows: ApprovalHistoryItem[]) => void = () => {};
  const promise = new Promise<ApprovalHistoryItem[]>((resolve) => {
    settle = resolve;
  });
  return { promise, settle: (rows: ApprovalHistoryItem[]) => settle(rows) };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.approvalHistory.mockResolvedValue([]);
});

// ---- AC5: the label and its tone class ------------------------------------

describe("a superseded row's outcome", () => {
  it("reads Superseded, while a row an operator dismissed by hand still reads Ignored", async () => {
    // Both arms together: a label change keyed on `status` alone renames all 119
    // ignored rows, and one keyed on nothing renames none. Only the pair sees it.
    mockApi.approvalHistory.mockResolvedValue([
      superseded({ id: "h1", title: "Decision needed — verify" }),
      decided({ id: "h2", title: "Merge queue stopped: PR #1261", status: "ignored" }),
    ]);
    renderList();

    const system = await screen.findByRole("button", { name: /Decision needed/ });
    expect(outcome(system)).toHaveTextContent("Superseded");
    expect(outcome(system)).not.toHaveTextContent("Ignored");

    const byHand = screen.getByRole("button", { name: /Merge queue stopped/ });
    expect(outcome(byHand)).toHaveTextContent("Ignored");
  });

  it("leaves the other four labels exactly as they were", async () => {
    // AC5: "the other four labels ... are unchanged". A `switch` rewritten around
    // `resolved_by` is the smallest change that gets "Superseded" right and
    // "Auto-approved" wrong.
    mockApi.approvalHistory.mockResolvedValue([
      decided({ id: "h1", title: "Approve Plan completion", status: "approved" }),
      decided({
        id: "h2",
        title: "Approve Review completion",
        status: "approved",
        resolved_by: "automation",
      }),
      decided({ id: "h3", title: "Allow Bash", status: "rejected" }),
      decided({ id: "h4", title: "Merge queue stopped: PR #1326", status: "ignored" }),
    ]);
    renderList();

    await screen.findByRole("button", { name: /Approve Plan completion/ });
    const labelFor = (name: RegExp) => outcome(screen.getByRole("button", { name })).textContent;
    expect(labelFor(/Approve Plan completion/)).toBe("Approved");
    expect(labelFor(/Approve Review completion/)).toBe("Auto-approved");
    expect(labelFor(/Allow Bash/)).toBe("Rejected");
    expect(labelFor(/Merge queue stopped/)).toBe("Ignored");
  });

  it("carries a tone class no other row carries, the operator-ignored one included", async () => {
    // D4: neutral, not the approved green and not the rejected red. Today the span
    // gets `approval-history-outcome--${status}`, for which no `--ignored` rule
    // exists, so the base green shows through on all 119 ignored rows.
    //
    // The operator-ignored row is in this list on purpose: compared only against
    // approved and rejected, today's `--ignored` already counts as "its own class"
    // and this test passed against the unfixed component. The superseded row needs
    // a class the row beside it does NOT share, or there is no tone to give it.
    mockApi.approvalHistory.mockResolvedValue([
      superseded({ id: "h1", title: "Decision needed — verify" }),
      decided({ id: "h2", title: "Approve Plan completion", status: "approved" }),
      decided({ id: "h3", title: "Allow Bash", status: "rejected" }),
      decided({ id: "h4", title: "Merge queue stopped: PR #1261", status: "ignored" }),
    ]);
    renderList();

    await screen.findByRole("button", { name: /Decision needed/ });
    const classes = (name: RegExp) => [...outcome(screen.getByRole("button", { name })).classList];
    const shared = [
      ...classes(/Approve Plan completion/),
      ...classes(/Allow Bash/),
      ...classes(/Merge queue stopped/),
      "approval-history-outcome",
    ];
    const own = classes(/Decision needed/).filter((cls) => !shared.includes(cls));
    expect(own).not.toHaveLength(0);
  });
});

// ---- AC7: the grounds, as text, inside the row -----------------------------

describe("the requeue's reason", () => {
  it("renders inside the row button, whole, with the full text in title=", async () => {
    mockApi.approvalHistory.mockResolvedValue([superseded({ closed_reason: LONG_REASON })]);
    renderList();

    const row = await screen.findByRole("button", { name: /Decision needed/ });
    // Inside the button, so it reaches the accessible name (D5); not beside it.
    expect(row).toHaveTextContent(LONG_REASON);
    const span = row.querySelector<HTMLElement>(`[title="${LONG_REASON}"]`);
    expect(span).not.toBeNull();
    // Truncation is the stylesheet's job, so the DOM must hold the whole string:
    // a server- or client-side slice would make the title= a lie.
    expect(span?.textContent).toBe(LONG_REASON);
  });

  it("is announced with the row, so a keyboard user hears the grounds", async () => {
    // D5/AC9: a title= on a non-focusable span reaches nobody. The row is the only
    // focusable thing here, so the reason has to be part of its accessible name.
    mockApi.approvalHistory.mockResolvedValue([superseded()]);
    renderList();

    const row = await screen.findByRole("button", { name: /the dispatch sanction shipped/ });
    expect(row.tagName).toBe("BUTTON");
    expect(row).not.toBeDisabled();
    expect(row).not.toHaveAttribute("tabindex", "-1");
  });

  it("adds no second action: the row's one action still opens the Timeline", async () => {
    // D2/D6. A reason rendered as an <a> or a nested <button> gives the row two
    // actions and makes the outer button's own activation ambiguous.
    mockApi.approvalHistory.mockResolvedValue([superseded({ ticket_id: "ticket_other" })]);
    renderList();

    const row = await screen.findByRole("button", { name: /Decision needed/ });
    expect(row.querySelectorAll("a, button")).toHaveLength(0);
    expect(within(row).queryByRole("link")).toBeNull();

    fireEvent.click(row);
    expect(navigateToTicketTab).toHaveBeenCalledTimes(1);
    expect(navigateToTicketTab).toHaveBeenCalledWith("ticket_other", "timeline");
  });

  it("is not rendered on a row no requeue superseded, even when one is stored", async () => {
    // D6: the 95 operator rows, the 8 closed-with-ticket and the 3 reference-survey
    // rows keep today's rendering. `ignore(reason=…)` writes `ignored_reason` for an
    // operator dismissal too, so a renderer gated on `closed_reason` being non-empty
    // rather than on `resolved_by` widens to all 106 rows silently.
    mockApi.approvalHistory.mockResolvedValue([
      decided({
        id: "h1",
        title: "Merge queue stopped: PR #1261",
        status: "ignored",
        closed_reason: "Dismissed: the PR was closed by hand.",
      }),
      decided({
        id: "h2",
        title: "Human action — publish the ref",
        status: "ignored",
        resolved_by: "closed-with-ticket",
        closed_reason: "Closed with its ticket.",
      }),
    ]);
    renderList();

    await screen.findByRole("button", { name: /Merge queue stopped/ });
    expect(screen.queryByText(/Dismissed: the PR was closed by hand/)).toBeNull();
    expect(screen.queryByText(/Closed with its ticket/)).toBeNull();
  });

  it("renders nothing extra when a superseded row carries no reason", async () => {
    // The server returns "" for the absent, empty and unparseable cases (AC6). An
    // empty span with a `title=""` is a focus-free but screen-reader-visible
    // artefact, and an em-dash placeholder invents a reason the row does not have.
    mockApi.approvalHistory.mockResolvedValue([superseded({ closed_reason: "" })]);
    renderList();

    const row = await screen.findByRole("button", { name: /Decision needed/ });
    expect(outcome(row)).toHaveTextContent("Superseded");
    expect(row.textContent).not.toContain("undefined");
    expect(row.querySelector('[title=""]')).toBeNull();
  });
});

// ---- AC8: the list takes superseded rows at the measured volume ------------

describe("the decided list at volume", () => {
  const thirteen = (): ApprovalHistoryItem[] => [
    superseded({
      id: "s1",
      title: "Human action — publish the integration ref",
      closed_reason: "Closed when 'verify' was requeued: the ref was published by hand.",
    }),
    superseded({ id: "s2", title: "Rework paused — implement", closed_reason: REASON }),
    ...Array.from({ length: 11 }, (_, index) =>
      decided({ id: `a${index}`, title: `Allow Bash ${index}`, status: "approved" }),
    ),
  ];

  it("shows eight rows and a Show all 13 toggle, with VISIBLE_ROWS unchanged", async () => {
    // D3: no new filter, no new grouping key, VISIBLE_ROWS still 8. Thirteen is the
    // worst live ticket carrying a superseded row.
    mockApi.approvalHistory.mockResolvedValue(thirteen());
    renderList();

    await screen.findByRole("button", { name: /publish the integration ref/ });
    expect(screen.getAllByRole("listitem")).toHaveLength(8);
    const toggle = screen.getByRole("button", { name: "Show all 13" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(toggle);
    expect(screen.getAllByRole("listitem")).toHaveLength(13);
    expect(screen.getByRole("button", { name: "Show fewer" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("keeps two superseded rows with different reasons as two rows, not one counted group", async () => {
    // `groupDecisions` keys on (ticket, title, status, resolved_by) and not on the
    // reason. Adding the reason to the key is the obvious "fix" and would split the
    // ×3 "Allow Bash" group that grouping exists for; leaving it out is correct, and
    // this is what reddens if a future pair of superseded rows shares a title.
    mockApi.approvalHistory.mockResolvedValue(thirteen());
    renderList();

    const first = await screen.findByRole("button", { name: /publish the integration ref/ });
    const second = screen.getByRole("button", { name: /Rework paused/ });
    expect(first).not.toBe(second);
    expect(first).toHaveTextContent("the ref was published by hand");
    expect(second).toHaveTextContent("the dispatch sanction shipped");
    expect(first).not.toHaveTextContent("×");
    expect(second).not.toHaveTextContent("×");
  });

  it("still groups repeated questions, and shows the newest answer's reason", async () => {
    // The accepted limit, pinned so a change to it is a decision: two superseded
    // rows sharing a ticket, title, status and resolved_by collapse, and the row
    // shows the FIRST (newest — the endpoint orders newest-first) one's reason,
    // deterministically, not whichever the map happened to keep last.
    mockApi.approvalHistory.mockResolvedValue([
      superseded({ id: "s1", closed_reason: "Closed when 'verify' was requeued: the newer one." }),
      superseded({ id: "s2", closed_reason: "Closed when 'verify' was requeued: the older one." }),
    ]);
    renderList();

    const row = await screen.findByRole("button", { name: /Decision needed/ });
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    expect(row).toHaveTextContent("×2");
    expect(row).toHaveTextContent("the newer one");
    expect(row).not.toHaveTextContent("the older one");
  });
});

// ---- AC9: the five states, not regressed -----------------------------------

describe("the decided list's five states", () => {
  it("says it is loading before the first answer arrives", async () => {
    const first = deferred();
    mockApi.approvalHistory.mockReturnValue(first.promise);
    renderList();

    expect(screen.getByText("Loading past decisions…")).toBeInTheDocument();
    first.settle([superseded()]);
    await screen.findByRole("button", { name: /Decision needed/ });
  });

  it("says nothing has been decided, in words the error state does not use", async () => {
    mockApi.approvalHistory.mockResolvedValue([]);
    renderList();

    const empty = await screen.findByText(/No approvals have been decided on this ticket yet/);
    // Distinct in wording from the error: an operator must not read a failed fetch
    // as "nothing was decided".
    expect(empty.textContent).not.toMatch(/Could not load/);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("reports a failure inline as an alert and refetches on Try again", async () => {
    mockApi.approvalHistory.mockRejectedValueOnce(new Error("history down"));
    renderList();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load past decisions: history down");
    expect(screen.queryByText(/No approvals have been decided/)).toBeNull();

    mockApi.approvalHistory.mockResolvedValue([superseded()]);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await screen.findByRole("button", { name: /Decision needed/ });
    expect(mockApi.approvalHistory).toHaveBeenCalledTimes(2);
  });

  it("disables Try again while the refetch is in flight, so a second click starts nothing", async () => {
    // AC9's one new obligation: today the button is not disabled while
    // `history.isFetching`, so an operator on a slow backend queues N fetches.
    mockApi.approvalHistory.mockRejectedValueOnce(new Error("history down"));
    renderList();

    await screen.findByRole("alert");
    const refetch = deferred();
    mockApi.approvalHistory.mockReturnValue(refetch.promise);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(mockApi.approvalHistory).toHaveBeenCalledTimes(2);

    refetch.settle([superseded()]);
    await screen.findByRole("button", { name: /Decision needed/ });
  });

  it("keeps the previous list rendered while a refetch is in flight", async () => {
    // D8's in_flight state: a background refetch must not blank the pane back to
    // the loading note, which reads as "this ticket has no decisions" for a beat.
    mockApi.approvalHistory.mockResolvedValue([superseded()]);
    const { client } = renderList();
    await screen.findByRole("button", { name: /Decision needed/ });

    const refetch = deferred();
    mockApi.approvalHistory.mockReturnValue(refetch.promise);
    void client.refetchQueries({ queryKey: ["approval-history", TICKET] });

    await waitFor(() => expect(mockApi.approvalHistory).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("button", { name: /Decision needed/ })).toBeInTheDocument();
    expect(screen.queryByText("Loading past decisions…")).toBeNull();

    refetch.settle([superseded()]);
  });
});
