/**
 * Adversarial cases for the reference library's delete modal.
 *
 * `ReferenceLibraryTabDelete.test.tsx` is the criteria's contract: the three
 * measured rows (coolify, openharness, a never-read source), the five states,
 * and the places the control lives. This file is the other half — the inputs
 * that fall between those three rows, and the sequences a single open-confirm-
 * close test cannot reach:
 *
 * * **Boundary counts.** Exactly one of something, and a source with coverage
 *   but no pass. Criterion 9's rule is "build the body from the non-zero counts
 *   only", and both of these are ways to read that rule as "look at `passes`".
 * * **Dismissal.** Criterion 10 names Escape *and the backdrop*, idle and in
 *   flight. Only Escape is driven today, and the backdrop is the one that is
 *   easy to leave wired to `onClose` unconditionally.
 * * **Stale list.** The list refetches at most every 60s, so the row the
 *   operator clicks may already be gone. A 404 is not the 409 and not a
 *   success; it must reach them in the modal they are standing in.
 * * **Sequence.** Open one row's modal, dismiss it, open another's. A delete
 *   that reads a source held in state rather than the one just chosen destroys
 *   the wrong row, and no single-row test can see it.
 *
 * Nothing here asserts wording that no document pins. Where the claim is about
 * copy it is written as the defect it rules out — a printed "0", an
 * ungrammatical "1 passes", a "nothing recorded" sentence over a source that
 * has 142 coverage entries.
 */

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import type { LibraryRow } from "../../../api/referenceLibraryApi";
import { useToastStore } from "../../../state/toastStore";
import { DEEP, LIBRARY, installLibraryMocks, listOf, mockApi, renderAt } from "./referenceLibraryTestSupport";

jest.mock("../../../api/client");

beforeEach(() => {
  installLibraryMocks();
});

function source(overrides: Partial<LibraryRow>): LibraryRow {
  return {
    ...LIBRARY.sources[0],
    state: "surveyed",
    passes: 0, findings: 0, unknowns: 0, open_unknowns: 0,
    coverage_entries: 0, tickets: 0, unresolved_refs: 0,
    ...overrides,
  };  // prettier-ignore
}

async function openDeleteFor(row: LibraryRow) {
  fireEvent.click(await screen.findByRole("button", { name: `${row.name} actions` }));
  fireEvent.click(screen.getByRole("menuitem", { name: `Delete ${row.name}…` }));
  return screen.findByRole("dialog");
}

async function openModalOver(rows: LibraryRow[], target = rows[0]) {
  mockApi.referenceLibrary.mockResolvedValue(listOf(rows));
  renderAt("/memory/library?view=all");
  return openDeleteFor(target);
}

const OK = { passes: 1, findings: 0, unknowns: 0, coverage_entries: 1 };

describe("counts at their boundaries (criterion 9)", () => {
  it("does not claim nothing was recorded when only the passes count is zero", async () => {
    // Mapped but never read: coverage exists, no pass does. Reading criterion 9's
    // rule off `passes` alone tells the operator nothing is recorded and then
    // destroys 142 rows.
    const mapped = source({ id: "m1", name: "mapped-repo", coverage_entries: 142, state: "queued" });
    const dialog = await openModalOver([mapped]);
    const body = dialog.textContent ?? "";

    expect(body).not.toContain("Nothing has been recorded against mapped-repo yet");
    expect(body).toContain("142 coverage entries");
    expect(body).not.toMatch(/\b0\b/);
  });

  it("never prints an ungrammatical count when exactly one of something goes", async () => {
    const single = source({
      id: "s1", name: "single-repo", passes: 1, findings: 1, unknowns: 1,
      open_unknowns: 1, coverage_entries: 1, tickets: 1,
    });  // prettier-ignore
    const dialog = await openModalOver([single]);
    const body = dialog.textContent ?? "";

    // The wording is the implementation's; "1 passes" is nobody's.
    for (const plural of ["1 passes", "1 findings", "1 unknowns", "1 coverage entries", "1 tickets"]) {
      expect(body).not.toContain(plural);
    }
    expect(body).toMatch(/\b1\b/);
  });

  it("states that the references go even when the source landed no ticket at all", async () => {
    // `LibraryRow.tickets` counts resolved ids only, so tickets=0 with
    // unresolved_refs>0 is a source whose every reference is unmatched. The
    // "no ticket is deleted" sentence must not swallow the references one.
    const refsOnly = source({ id: "r1", name: "legacy-only", passes: 3, tickets: 0, unresolved_refs: 12 });
    const dialog = await openModalOver([refsOnly]);
    const body = dialog.textContent ?? "";

    expect(body).toContain("No ticket is deleted.");
    expect(body).toMatch(/12 .*references/);
    expect(body).not.toMatch(/\b0\b/);
  });

  it("prints no count sentence at all for the source that has nothing", async () => {
    const empty = source({ id: "e1", name: "empty-repo", state: "queued", last_read_at: null });
    const dialog = await openModalOver([empty]);
    const body = dialog.textContent ?? "";

    expect(body).not.toMatch(/destroys/i);
    expect(body).toContain("Nothing has been recorded against empty-repo yet");
  });
});

describe("dismissing it (criterion 10)", () => {
  const backdrop = () => {
    const found = document.body.querySelector(".modal-overlay");
    if (!found) throw new Error("the modal rendered no backdrop");
    return found;
  };

  it("dismisses on the backdrop while idle, having called nothing", async () => {
    const row = source({ id: "b1", name: "idle-repo", passes: 2 });
    await openModalOver([row]);

    fireEvent.click(backdrop());

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(mockApi.deleteLibrarySource).not.toHaveBeenCalled();
  });

  it("ignores the backdrop while the delete is in flight", async () => {
    const row = source({ id: "b2", name: "busy-repo", passes: 2 });
    mockApi.deleteLibrarySource.mockReturnValue(new Promise(() => {}));
    const dialog = await openModalOver([row]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete busy-repo" }));
    await within(dialog).findByRole("button", { name: "Deleting busy-repo…" });

    fireEvent.click(backdrop());

    // An irreversible action already sent, and the operator looking at a list
    // with the row still on it, is the worst place to lose the modal.
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(mockApi.deleteLibrarySource).toHaveBeenCalledTimes(1);
  });

  it("still tells the operator when the delete fails after Cancel was pressed in flight", async () => {
    // `ConfirmDialog`'s Cancel stays usable in flight, so the modal that is
    // this delete's only failure surface can be gone before the request
    // answers: `meta.suppressErrorToast` is set on the strength of the inline
    // alert. The failure has to find the operator somewhere else.
    const row = source({ id: "b3", name: "cancel-repo", passes: 2 });
    let reject: (error: unknown) => void = () => {};
    mockApi.deleteLibrarySource.mockReturnValue(
      new Promise((_resolve, rejectFn) => {
        reject = rejectFn;
      }),
    );
    useToastStore.setState({ toasts: [] });
    const dialog = await openModalOver([row]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete cancel-repo" }));
    await within(dialog).findByRole("button", { name: "Deleting cancel-repo…" });

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await act(async () => {
      reject(new ApiError(500, "a pass is still being read"));
      await Promise.resolve();
    });

    await waitFor(() => {
      const told =
        useToastStore.getState().toasts.length > 0 || screen.queryAllByRole("alert").length > 0;
      expect(told).toBe(true);
    });
  });

  it("names the reason in what it tells them, not just that something failed", async () => {
    // The weakness in the test above: "a toast exists, or an alert exists"
    // passes for a bare "Action failed" with the server's reason dropped, and
    // the reason is the whole value of reporting it at all — the operator
    // cannot act on "something went wrong" and the row is still on the list.
    const row = source({ id: "b4", name: "reason-repo", passes: 2 });
    let reject: (error: unknown) => void = () => {};
    mockApi.deleteLibrarySource.mockReturnValue(
      new Promise((_resolve, rejectFn) => {
        reject = rejectFn;
      }),
    );
    useToastStore.setState({ toasts: [] });
    const dialog = await openModalOver([row]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete reason-repo" }));
    await within(dialog).findByRole("button", { name: "Deleting reason-repo…" });

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await act(async () => {
      reject(new ApiError(409, "the pass is 3 days old"));
      await Promise.resolve();
    });

    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
    const [toast] = useToastStore.getState().toasts;
    expect(toast.tone).toBe("error");
    expect(toast.title).toContain("reason-repo");
    expect(toast.message).toContain("the pass is 3 days old");
  });

  it("leaves a failure that arrives with the modal still open to the inline alert alone", async () => {
    // The other half of the same criterion, and the mutant the dismissal test
    // cannot see: a hook that toasts every failure rather than only a
    // dismissed one. `meta.suppressErrorToast` is set here because the 409's
    // pass and its age belong beside the controls the operator may want to
    // change; a sticky toast saying the same thing less well is the duplicate
    // that comment rules out.
    const row = source({ id: "b5", name: "open-repo", passes: 2 });
    mockApi.deleteLibrarySource.mockRejectedValue(new ApiError(409, "the pass is 3 days old"));
    useToastStore.setState({ toasts: [] });
    const dialog = await openModalOver([row]);

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete open-repo" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("the pass is 3 days old");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(useToastStore.getState().toasts).toHaveLength(0);
  });
});

describe("what the operator meets when the list was stale", () => {
  it("names a 404 inline rather than closing as though it had deleted something", async () => {
    // Somebody else deleted it inside the 60s refetch window. The row is gone
    // either way, but a success toast would claim this operator did it.
    const row = source({ id: "g1", name: "gone-repo", passes: 4 });
    mockApi.deleteLibrarySource.mockRejectedValue(new ApiError(404, "Source not found"));
    const dialog = await openModalOver([row]);

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete gone-repo" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/not found/i);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Delete gone-repo" })).toBeEnabled();
  });

  it("clears the last failure when the operator tries again", async () => {
    const row = source({ id: "t1", name: "retry-repo", passes: 4 });
    mockApi.deleteLibrarySource
      .mockRejectedValueOnce(new ApiError(500, "database is locked"))
      .mockResolvedValueOnce(OK);
    const dialog = await openModalOver([row]);
    const confirm = within(dialog).getByRole("button", { name: "Delete retry-repo" });

    fireEvent.click(confirm);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/database is locked/);
    mockApi.referenceLibrary.mockResolvedValue(listOf([]));
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete retry-repo" }));

    await waitFor(() => expect(mockApi.deleteLibrarySource).toHaveBeenCalledTimes(2));
    // A stale "database is locked" left under a successful retry is a lie the
    // operator has no way to resolve.
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});

describe("one modal, several rows", () => {
  it("deletes the row whose menu was used, not the one opened before it", async () => {
    const first = source({ id: "src-first", name: "first-repo", passes: 2 });
    const next = source({ id: "src-next", name: "next-repo", passes: 9 });
    mockApi.deleteLibrarySource.mockResolvedValue(OK);
    const dialog = await openModalOver([first, next], first);

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const second = await openDeleteFor(next);

    expect(second.textContent ?? "").toContain("9 passes");
    fireEvent.click(within(second).getByRole("button", { name: "Delete next-repo" }));

    await waitFor(() => expect(mockApi.deleteLibrarySource).toHaveBeenCalledTimes(1));
    expect(mockApi.deleteLibrarySource).toHaveBeenCalledWith("src-next");
  });

  it("leaves the other rows on the list after one of them is deleted", async () => {
    const goes = source({ id: "src-goes", name: "goes-repo", passes: 2 });
    const stays = source({ id: "src-stays", name: "stays-repo", passes: 3 });
    mockApi.deleteLibrarySource.mockResolvedValue(OK);
    const dialog = await openModalOver([goes, stays], goes);
    mockApi.referenceLibrary.mockResolvedValue(listOf([stays]));

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete goes-repo" }));

    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "goes-repo actions" })).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "stays-repo actions" })).toBeInTheDocument();
  });

  it("does not offer Delete for a source the detail panel says is already gone", async () => {
    // The panel's own "no longer in the library" state is for the case where
    // somebody else deleted it; offering Delete there is an action with nothing
    // to act on.
    mockApi.referenceLibrary.mockResolvedValue(listOf([]));
    mockApi.referenceSource.mockRejectedValue(new ApiError(404, "Source not found"));
    renderAt("/memory/library/src-gone");

    await screen.findByText("This source is no longer in the library.");
    expect(screen.queryByRole("menuitem", { name: /^Delete/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /actions$/ })).not.toBeInTheDocument();
  });
});

describe("the detail panel's copy reads the same row as the list's", () => {
  it("shows the same counts from the detail panel's menu as from the row's", async () => {
    const row = source({
      id: "src-both", name: "both-repo", passes: 5, findings: 43,
      unknowns: 5, open_unknowns: 2, coverage_entries: 142, tickets: 28,
    });  // prettier-ignore
    mockApi.referenceLibrary.mockResolvedValue(listOf([row]));
    const list = renderAt("/memory/library?view=all");
    const fromList = (await openDeleteFor(row)).textContent ?? "";
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    // Unmounted before the second tree goes up: two mounted libraries would put
    // two of every control in the document and neither query could tell them apart.
    list.unmount();

    mockApi.referenceSource.mockResolvedValue({
      ...DEEP, source: row, tickets: [], unresolved_refs: [], passes: [], initiatives: [],
    });  // prettier-ignore
    renderAt("/memory/library/src-both");
    await screen.findByRole("heading", { level: 2, name: "both-repo" });
    // The panel and the row behind it carry the same menu; either answers.
    const panel = screen.getByRole("region", { name: "both-repo" });
    fireEvent.click(within(panel).getByRole("button", { name: "both-repo actions" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete both-repo…" }));
    const fromPanel = (await screen.findByRole("dialog")).textContent ?? "";

    // `LibraryDetail.source` *is* a `LibraryRow`, so the two surfaces must not
    // be able to disagree about what the delete destroys.
    expect(fromPanel).toBe(fromList);
  });
});
