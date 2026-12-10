import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import type { DeleteSourceResult, LibraryRow } from "../../../api/referenceLibraryApi";
import { useToastStore } from "../../../state/toastStore";
import {
  DEEP,
  LIBRARY,
  installLibraryMocks,
  listOf,
  mockApi,
  renderAt,
  renderAtWithAppQueryClient,
} from "./referenceLibraryTestSupport";

jest.mock("../../../api/client");

beforeEach(() => {
  installLibraryMocks();
});

// ─────────────────── deleting a source from the library ───────────────────
//
// The binding design document is "UI design — deleting a reference source and a
// catalog repo" (artifact 2555724e-c724-4e61-9197-36e99d6ab5b8), decisions 1–15.
// Measured from the live database on 2026-11-02: 113 of 154 sources have zero
// findings, 51 have zero tickets, 5 have never been read — so the all-zero
// modal is the common case, and the three rows below are the real shapes.

/** `coolify` — the largest by recorded rows: all four counts are non-zero. */
const COOLIFY: LibraryRow = {
  ...LIBRARY.sources[0],
  id: "src-coolify", name: "coolify", url: "https://github.com/coollabsio/coolify",
  state: "surveyed", passes: 5, findings: 43, unknowns: 5, open_unknowns: 2,
  coverage_entries: 142, tickets: 28, unresolved_refs: 0,
};  // prettier-ignore

/** `openharness` — the largest by passes, with zero findings and zero unknowns. */
const OPENHARNESS: LibraryRow = {
  ...LIBRARY.sources[0],
  id: "src-openharness", name: "openharness", url: "https://github.com/acme/openharness",
  state: "surveyed", passes: 24, findings: 0, unknowns: 0, open_unknowns: 0,
  coverage_entries: 10, tickets: 107, unresolved_refs: 0,
};  // prettier-ignore

/** The common case: never read, nothing recorded, no ticket. */
const NEVER_READ: LibraryRow = {
  ...LIBRARY.sources[0],
  id: "src-fresh", name: "fresh-repo", url: "https://github.com/acme/fresh-repo",
  state: "queued", passes: 0, findings: 0, unknowns: 0, open_unknowns: 0,
  coverage_entries: 0, tickets: 0, unresolved_refs: 0, last_read_at: null,
};  // prettier-ignore

function refusal(source: LibraryRow, ordinal = 25, carrier = "lg-survey-f-3") {
  return new ApiError(
    409,
    `A pass of ${source.name} is being read now.`,
    undefined,
    {
      detail:
        `Pass ${ordinal} of ${source.name} has been dispatched for 3 hours, carried by ` +
        `${carrier}. Deleting is refused while a pass is running.`,
      reading_pass: {
        id: "pass-25",
        ordinal,
        carrier_ticket_external_id: carrier,
        dispatched_at: "2026-11-02T05:00:00",
        dispatched_age: "3 hours",
      },
    },
  );
}

/** Open the row's overflow menu and pick its Delete item. */
async function openDeleteFor(source: LibraryRow) {
  fireEvent.click(await screen.findByRole("button", { name: `${source.name} actions` }));
  fireEvent.click(screen.getByRole("menuitem", { name: `Delete ${source.name}…` }));
  return screen.findByRole("dialog");
}

describe("where Delete lives (design decisions 4, 5, 6, 11, 12)", () => {
  it("is a danger item in an Actions column's overflow menu, not a bare per-row button", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    renderAt("/memory/library?view=all");
    const table = await screen.findByRole("table");
    // A real column header, and unsortable: the new column compares nothing.
    const header = within(table).getByRole("columnheader", { name: "Actions" });
    expect(header.tagName).toBe("TH");
    expect(header).toHaveAttribute("scope", "col");
    expect(within(header).queryByRole("button")).not.toBeInTheDocument();
    expect(header.getAttribute("aria-sort")).not.toMatch(/ascending|descending/);
    const trigger = within(table).getByRole("button", { name: "coolify actions" });
    expect(trigger).toHaveAttribute("aria-haspopup", "menu");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    // No bare Delete anywhere in the row: at 154 rows that is one mis-click per row.
    expect(within(table).queryByRole("button", { name: /^Delete/ })).not.toBeInTheDocument();

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    const item = screen.getByRole("menuitem", { name: "Delete coolify…" });
    expect(item.className).toMatch(/danger/);
  });

  it("adds no filter, grouping or sort, and leaves Keep/Drop inline", async () => {
    const awaiting = { ...NEVER_READ, id: "a1", name: "pending-repo", state: "awaiting_approval" as const, approval_id: "card-1" };
    mockApi.referenceLibrary.mockResolvedValue(listOf([awaiting]));
    renderAt("/memory/library?view=all");
    const table = await screen.findByRole("table");
    expect(within(table).getByRole("group", { name: "Keep or drop pending-repo" })).toBeInTheDocument();
    expect(within(table).getByRole("button", { name: "pending-repo actions" })).toBeInTheDocument();
    expect(screen.getAllByRole("searchbox", { name: "Search sources" })).toHaveLength(1);
  });

  it("offers Delete on a Reading row and on a Refused one, because the refusal is the server's", async () => {
    const reading = { ...COOLIFY, id: "r1", name: "busy-repo", state: "reading" as const };
    const refused = { ...NEVER_READ, id: "x1", name: "dropped-repo", state: "refused" as const };
    mockApi.referenceLibrary.mockResolvedValue(listOf([reading, refused]));
    renderAt("/memory/library?view=all");
    await screen.findByRole("table");
    for (const source of [reading, refused]) {
      const trigger = screen.getByRole("button", { name: `${source.name} actions` });
      expect(trigger).toBeEnabled();
      fireEvent.click(trigger);
      expect(screen.getByRole("menuitem", { name: `Delete ${source.name}…` })).toBeEnabled();
      fireEvent.click(trigger);
    }
  });

  it("warns on a reading row with a status note, and keeps its confirm enabled", async () => {
    const reading = { ...COOLIFY, id: "r1", name: "busy-repo", state: "reading" as const };
    mockApi.referenceLibrary.mockResolvedValue(listOf([reading]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(reading);
    expect(within(dialog).getByRole("status")).toHaveTextContent(
      "A pass of busy-repo is being read now; deleting is refused while a pass is running.",
    );
    expect(within(dialog).getByRole("button", { name: "Delete busy-repo" })).toBeEnabled();
  });

  it("auto-focuses nothing inside the modal, and never the confirm", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);
    expect(within(dialog).getByRole("button", { name: "Delete coolify" })).not.toHaveFocus();
  });

  it("returns focus to the menu trigger it was opened from", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    renderAt("/memory/library?view=all");
    const trigger = await screen.findByRole("button", { name: "coolify actions" });
    const dialog = await openDeleteFor(COOLIFY);
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("is in the detail panel's head too, in the same menu", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    mockApi.referenceSource.mockResolvedValue({ ...DEEP, source: COOLIFY, tickets: [], unresolved_refs: [], passes: [], initiatives: [] });
    renderAt("/memory/library/src-coolify");
    await screen.findByRole("heading", { level: 2, name: "coolify" });
    // The row behind the panel carries the same menu, so scope to the panel.
    const panel = screen.getByRole("region", { name: "coolify" });
    const trigger = within(panel).getByRole("button", { name: "coolify actions" });
    // Not adjacent to the panel's most-used navigation control.
    expect(trigger.closest(".rl-detail-head")).not.toBeNull();
    fireEvent.click(trigger);
    expect(screen.getByRole("menuitem", { name: "Delete coolify…" })).toBeInTheDocument();
  });
});

describe("what the warning says (criterion 9 / design decisions 8, 9)", () => {
  const bodyOf = (dialog: HTMLElement) => dialog.textContent ?? "";

  it("says nothing was recorded, rather than printing four zeros", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([NEVER_READ]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(NEVER_READ);
    expect(bodyOf(dialog)).toContain(
      "Nothing has been recorded against fresh-repo yet — it has never been read.",
    );
    // What stays gets its own sentence even when nothing is destroyed.
    expect(bodyOf(dialog)).toContain("No ticket is deleted.");
    expect(bodyOf(dialog)).not.toMatch(/\b0\b/);
    // No spinner, no skeleton: the counts came with the row.
    expect(within(dialog).queryByTestId("pane-skeleton")).not.toBeInTheDocument();
    expect(within(dialog).queryAllByRole("status")).toEqual([]);
  });

  it("prints only the non-zero counts for openharness, and names what is kept", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([OPENHARNESS]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(OPENHARNESS);
    expect(bodyOf(dialog)).toContain("destroys 24 passes and 10 coverage entries.");
    expect(bodyOf(dialog)).toContain(
      "Its 107 tickets and the learnings recorded on them are kept.",
    );
    expect(bodyOf(dialog)).not.toMatch(/findings/i);
    expect(bodyOf(dialog)).not.toMatch(/unknowns/i);
    expect(bodyOf(dialog)).not.toMatch(/\b0\b/);
  });

  it("prints all four for coolify, and is not a bullet list of the twelve tables", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);
    const body = bodyOf(dialog);
    for (const phrase of ["5 passes", "43 findings", "5 unknowns", "142 coverage entries"]) {
      expect(body).toContain(phrase);
    }
    expect(body).toContain("Its 28 tickets and the learnings recorded on them are kept.");
    expect(body).not.toMatch(/survey_(passes|findings|coverage|unknowns)/);
    expect(within(dialog).queryAllByRole("listitem")).toEqual([]);
  });

  it("states that unmatched ticket references go, since the ticket count excludes them", async () => {
    const withRefs = { ...COOLIFY, id: "u1", name: "legacy-repo", tickets: 71, unresolved_refs: 41 };
    mockApi.referenceLibrary.mockResolvedValue(listOf([withRefs]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(withRefs);
    const body = bodyOf(dialog);
    expect(body).toContain("Its 71 tickets and the learnings recorded on them are kept.");
    expect(body).toMatch(/41 .*references/);
  });

  it("names its title and its submit for the action, never Submit or Saving…", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);
    expect(dialog).toHaveAccessibleName(expect.stringContaining("coolify"));
    expect(within(dialog).getByRole("button", { name: "Delete coolify" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
    // A delete records no reason, so no textarea stands between the operator and it.
    expect(within(dialog).queryByRole("textbox")).not.toBeInTheDocument();
  });
});

describe("the delete's five states (criterion 10)", () => {
  it("drives the whole flow and calls the delete exactly once", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY, NEVER_READ]));
    mockApi.deleteLibrarySource.mockResolvedValue({
      passes: 5, findings: 43, unknowns: 5, coverage_entries: 142,
    });  // prettier-ignore
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);
    mockApi.referenceLibrary.mockResolvedValue(listOf([NEVER_READ]));

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete coolify" }));

    await waitFor(() => expect(mockApi.deleteLibrarySource).toHaveBeenCalledTimes(1));
    expect(mockApi.deleteLibrarySource).toHaveBeenCalledWith("src-coolify");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "coolify" })).not.toBeInTheDocument(),
    );
    expect(
      useToastStore.getState().toasts.map((t) => `${t.title} ${t.message ?? ""}`).join(" "),
    ).toContain("coolify");
  });

  it("disables the confirm while in flight, reads Deleting …, and fires no second request", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    let release: (value: DeleteSourceResult) => void = () => {};
    mockApi.deleteLibrarySource.mockReturnValue(new Promise((resolve) => (release = resolve)));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);

    const confirm = within(dialog).getByRole("button", { name: "Delete coolify" });
    fireEvent.click(confirm);

    const busy = await within(dialog).findByRole("button", { name: "Deleting coolify…" });
    expect(busy).toBeDisabled();
    fireEvent.click(busy);
    // Escape and the backdrop do not dismiss while the delete is in flight.
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(mockApi.deleteLibrarySource).toHaveBeenCalledTimes(1);
    release({ passes: 5, findings: 43, unknowns: 5, coverage_entries: 142 });
  });

  it("dismisses on Escape while idle, having called nothing", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(mockApi.deleteLibrarySource).not.toHaveBeenCalled();
  });

  it("keeps the modal open and names an ordinary failure inline", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    mockApi.deleteLibrarySource.mockRejectedValue(new ApiError(500, "database is locked"));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(COOLIFY);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete coolify" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/database is locked/);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Delete coolify" })).toBeEnabled();
  });

  it("shows a 409 refusal inline, naming the pass, and leaves the confirm enabled", async () => {
    const reading = { ...COOLIFY, id: "r1", name: "busy-repo", state: "reading" as const };
    mockApi.referenceLibrary.mockResolvedValue(listOf([reading]));
    mockApi.deleteLibrarySource.mockRejectedValue(refusal(reading));
    renderAt("/memory/library?view=all");
    const dialog = await openDeleteFor(reading);
    // The pre-emptive note is there first; the server's refusal replaces it.
    expect(within(dialog).getByRole("status")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete busy-repo" }));

    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent(/Pass 25 of busy-repo/);
    expect(alert).toHaveTextContent(/lg-survey-f-3/);
    expect(alert).toHaveTextContent(/3 hours/);
    expect(within(dialog).queryAllByRole("status")).toEqual([]);
    // Never a toast-and-close: that discards the only place the reason was shown.
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Delete busy-repo" })).toBeEnabled();
  });

  it("reports the refusal once, inline, with no duplicate global toast", async () => {
    const reading = { ...COOLIFY, id: "r2", name: "busy-repo", state: "reading" as const };
    mockApi.referenceLibrary.mockResolvedValue(listOf([reading]));
    mockApi.deleteLibrarySource.mockRejectedValue(refusal(reading));
    // The app's own client, whose MutationCache toasts every unsuppressed
    // failure: the bare test client cannot tell the two apart, and did not.
    renderAtWithAppQueryClient("/memory/library?view=all");
    const dialog = await openDeleteFor(reading);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete busy-repo" }));

    await within(dialog).findByRole("alert");
    // Other panels on the page toast their own unmocked reads; none of them may
    // be the refusal, which belongs in the dialog and nowhere else.
    expect(
      useToastStore.getState().toasts.filter((t) => /busy-repo|Action failed/.test(`${t.title} ${t.message}`)),
    ).toEqual([]);
  });

  it("closes the detail panel by landing the operator back on the list", async () => {
    mockApi.referenceLibrary.mockResolvedValue(listOf([COOLIFY]));
    mockApi.referenceSource.mockResolvedValue({ ...DEEP, source: COOLIFY, tickets: [], unresolved_refs: [], passes: [], initiatives: [] });
    mockApi.deleteLibrarySource.mockResolvedValue({ passes: 5, findings: 43, unknowns: 5, coverage_entries: 142 });
    renderAt("/memory/library/src-coolify?view=all");
    await screen.findByRole("heading", { level: 2, name: "coolify" });
    const panel = screen.getByRole("region", { name: "coolify" });
    fireEvent.click(within(panel).getByRole("button", { name: "coolify actions" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete coolify…" }));
    const dialog = await screen.findByRole("dialog");
    mockApi.referenceLibrary.mockResolvedValue(listOf([]));

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete coolify" }));

    // Back on the list with the view preserved — never dropped on the panel's
    // "This source is no longer in the library." state, which is for the case
    // where somebody else deleted it.
    await waitFor(() => expect(screen.getByTestId("path")).toHaveTextContent(/^\/memory\/library$/));
    expect(screen.getByTestId("search")).toHaveTextContent("?view=all");
    expect(screen.queryByText("This source is no longer in the library.")).not.toBeInTheDocument();
  });
});
