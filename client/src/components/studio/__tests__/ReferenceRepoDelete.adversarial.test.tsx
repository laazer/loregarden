/**
 * Adversarial cases for deleting a repo from a workspace's reference catalog.
 *
 * `ReferenceRepoDelete.test.tsx` binds the control, the confirm and the clone
 * flag over a one-repo catalog. This file is the part a one-repo catalog
 * cannot show, plus the two sequences where the destructive flag is easiest to
 * get wrong:
 *
 * * **More than one repo.** Every control is named for its repo, and a list
 *   whose Delete is wired to the first row is invisible with one row in it.
 * * **The clone flag across a retry.** The operator ticks "also delete the
 *   clone", the delete fails, and they press again. Resetting the box to its
 *   default between the two attempts quietly changes what the second one does.
 * * **The clone flag across a dismissal.** The opposite risk: a ticked box
 *   that survives a cancel and reappears ticked on the next repo arms a
 *   destructive option nobody chose this time.
 * * **In flight.** One request per confirm, on a delete that removes a clone
 *   from disk.
 *
 * Measured 2026-11-02: `reference_repos` holds 0 rows in every workspace, so
 * none of this is reachable on live data and these tests are the only place it
 * is exercised at all.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import { api } from "../../../api/client";
import type { ReferenceRepo } from "../../../api/types";
import { useToastStore } from "../../../state/toastStore";
import { ReferenceRepoPicker } from "../ReferenceRepos";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

function repo(overrides: Partial<ReferenceRepo>): ReferenceRepo {
  return {
    id: "repo-1",
    workspace_slug: "loregarden",
    url: "https://github.com/nousresearch/hermes-agent",
    slug: "github.com/nousresearch/hermes-agent",
    name: "hermes-agent",
    local_path: "/cache/github.com/nousresearch/hermes-agent",
    default_branch: "main",
    head_sha: "abc123",
    notes: "",
    cloned: true,
    last_synced_at: null,
    created_at: "2026-07-27T00:00:00Z",
    updated_at: "2026-07-27T00:00:00Z",
    ...overrides,
  };
}

const FIRST = repo({});
const SECOND = repo({
  id: "repo-2",
  url: "https://github.com/acme/widget",
  slug: "github.com/acme/widget",
  name: "widget",
  local_path: "/cache/github.com/acme/widget",
});

function renderPicker(selectedIds: string[] = [], onChange = jest.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <ReferenceRepoPicker workspaceSlug="loregarden" selectedIds={selectedIds} onChange={onChange} />
    </QueryClientProvider>,
  );
  return { ...view, onChange, client };
}

async function openDeleteFor(target: ReferenceRepo) {
  fireEvent.click(
    await screen.findByRole("button", { name: `Delete ${target.slug} from the catalog` }),
  );
  return screen.findByRole("dialog");
}

const cloneBoxIn = (dialog: HTMLElement, target: ReferenceRepo) =>
  within(dialog).getByRole("checkbox", { name: `Also delete the clone at ${target.local_path}` });

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.referenceRepos.mockResolvedValue([FIRST, SECOND]);
});

describe("a catalog with more than one repo in it", () => {
  it("deletes the repo whose own Delete was pressed", async () => {
    mockApi.deleteReferenceRepo.mockResolvedValue({ ok: true });
    renderPicker();
    const dialog = await openDeleteFor(SECOND);

    expect(dialog).toHaveAccessibleName(`Delete ${SECOND.slug} from the catalog?`);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${SECOND.slug}` }));

    await waitFor(() => expect(mockApi.deleteReferenceRepo).toHaveBeenCalledTimes(1));
    expect(mockApi.deleteReferenceRepo).toHaveBeenCalledWith(SECOND.id, false);
  });

  it("offers the clone at the path of the repo being deleted, not the first one's", async () => {
    renderPicker();
    const dialog = await openDeleteFor(SECOND);
    expect(cloneBoxIn(dialog, SECOND)).toBeInTheDocument();
    expect(
      within(dialog).queryByRole("checkbox", { name: `Also delete the clone at ${FIRST.local_path}` }),
    ).not.toBeInTheDocument();
  });

  it("leaves a repo that was not ticked out of the selection entirely", async () => {
    // Only the deleted id is dropped. A filter applied unconditionally rewrites
    // the composed session's selection on every delete.
    mockApi.deleteReferenceRepo.mockResolvedValue({ ok: true });
    const { onChange } = renderPicker([FIRST.id]);
    const dialog = await openDeleteFor(SECOND);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${SECOND.slug}` }));

    await waitFor(() => expect(mockApi.deleteReferenceRepo).toHaveBeenCalled());
    for (const call of onChange.mock.calls) {
      expect(call[0]).toEqual([FIRST.id]);
    }
  });
});

describe("the clone flag across a second attempt", () => {
  it("still removes the clone when a failed delete is retried", async () => {
    mockApi.deleteReferenceRepo
      .mockRejectedValueOnce(new ApiError(500, "clone is in use"))
      .mockResolvedValueOnce({ ok: true });
    renderPicker();
    const dialog = await openDeleteFor(FIRST);
    fireEvent.click(cloneBoxIn(dialog, FIRST));

    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/clone is in use/);
    expect(cloneBoxIn(dialog, FIRST)).toBeChecked();

    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));

    await waitFor(() => expect(mockApi.deleteReferenceRepo).toHaveBeenCalledTimes(2));
    // Both attempts must mean the same thing; a box reset between them changes
    // what the operator is confirming without telling them.
    for (const call of mockApi.deleteReferenceRepo.mock.calls) {
      expect(call).toEqual([FIRST.id, true]);
    }
  });

  it("does not carry a ticked clone box over to the next repo", async () => {
    renderPicker();
    const first = await openDeleteFor(FIRST);
    fireEvent.click(cloneBoxIn(first, FIRST));
    fireEvent.keyDown(first, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    const second = await openDeleteFor(SECOND);

    // Default unchecked, every time: the clone is re-fetchable and arming its
    // removal is a choice made per repo.
    expect(cloneBoxIn(second, SECOND)).not.toBeChecked();
  });
});

describe("while the delete is in flight", () => {
  it("sends one request however many times the confirm is pressed", async () => {
    mockApi.deleteReferenceRepo.mockReturnValue(new Promise(() => {}));
    renderPicker();
    const dialog = await openDeleteFor(FIRST);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));

    const busy = await within(dialog).findByRole("button", { name: /Deleting/ });
    expect(busy).toBeDisabled();
    fireEvent.click(busy);
    fireEvent.click(busy);

    expect(mockApi.deleteReferenceRepo).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("keeps the other repo's Delete reachable after one is removed", async () => {
    mockApi.deleteReferenceRepo.mockResolvedValue({ ok: true });
    renderPicker();
    const dialog = await openDeleteFor(FIRST);
    mockApi.referenceRepos.mockResolvedValue([SECOND]);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));

    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: `Delete ${FIRST.slug} from the catalog` }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.getByRole("button", { name: `Delete ${SECOND.slug} from the catalog` }),
    ).toBeInTheDocument();
  });
});

describe("dismissing the confirm while the delete is still in flight", () => {
  // `ConfirmDialog`'s Cancel and close icon stay usable in flight, so the
  // dialog that is this delete's ONLY failure surface can be dismissed before
  // the request answers: `meta.suppressErrorToast` is set on the strength of
  // "the dialog keeps the failure inline beside the clone checkbox", and
  // `onClose` calls `remove.reset()`, which detaches the observer. A delete
  // that then fails reaches nobody — no alert, no toast, and the repo is still
  // in the catalog.
  it("still tells the operator when the delete fails after the dialog is dismissed", async () => {
    let reject: (error: unknown) => void = () => {};
    mockApi.deleteReferenceRepo.mockReturnValue(
      new Promise((_resolve, rejectFn) => {
        reject = rejectFn;
      }),
    );
    useToastStore.setState({ toasts: [] });
    renderPicker();
    const dialog = await openDeleteFor(FIRST);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));
    await within(dialog).findByRole("button", { name: /Deleting/ });

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await act(async () => {
      reject(new ApiError(500, "clone is in use"));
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
    // the reason is the whole value of reporting it — the operator cannot act
    // on "something went wrong", and the repo is still in the catalog.
    let reject: (error: unknown) => void = () => {};
    mockApi.deleteReferenceRepo.mockReturnValue(
      new Promise((_resolve, rejectFn) => {
        reject = rejectFn;
      }),
    );
    useToastStore.setState({ toasts: [] });
    renderPicker();
    const dialog = await openDeleteFor(FIRST);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));
    await within(dialog).findByRole("button", { name: /Deleting/ });

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await act(async () => {
      reject(new ApiError(500, "clone is in use"));
      await Promise.resolve();
    });

    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
    const [toast] = useToastStore.getState().toasts;
    expect(toast.tone).toBe("error");
    expect(toast.title).toContain(FIRST.slug);
    expect(toast.message).toContain("clone is in use");
  });

  it("leaves a failure that arrives with the dialog still open to the inline alert alone", async () => {
    // The other half of the same criterion, and the mutant the dismissal test
    // cannot see: a hook that toasts every failure rather than only a
    // dismissed one. `meta.suppressErrorToast` is set here because the failure
    // belongs beside the clone checkbox the operator may want to change before
    // retrying; the global toast is the duplicate that comment rules out.
    mockApi.deleteReferenceRepo.mockRejectedValue(new ApiError(500, "clone is in use"));
    useToastStore.setState({ toasts: [] });
    renderPicker();
    const dialog = await openDeleteFor(FIRST);

    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("clone is in use");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(useToastStore.getState().toasts).toHaveLength(0);
  });

  it("still carries the reason when the operator reopens the dialog with the delete in flight", async () => {
    // Cancel then Delete again is the one sequence that runs the *reopen* path
    // with the request still unanswered; the dismissal test above never
    // reopens, so a dismissal forgotten there is invisible to it. What this
    // pins is the outcome — the reason still reaches the operator — and not
    // the mechanism both call sites name in their comments: measured here,
    // `remove.reset()` mid-flight does NOT stop `onError` firing, so the
    // `isPending` guard on reset is not what carries this, and no test can
    // pin a detachment that does not happen. Recorded as an unproven claim on
    // the ticket rather than asserted.
    let reject: (error: unknown) => void = () => {};
    mockApi.deleteReferenceRepo.mockReturnValue(
      new Promise((_resolve, rejectFn) => {
        reject = rejectFn;
      }),
    );
    useToastStore.setState({ toasts: [] });
    renderPicker();
    const dialog = await openDeleteFor(FIRST);
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${FIRST.slug}` }));
    await within(dialog).findByRole("button", { name: /Deleting/ });

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await openDeleteFor(FIRST);

    await act(async () => {
      reject(new ApiError(500, "clone is in use"));
      await Promise.resolve();
    });

    await waitFor(() => {
      const inline = screen.queryAllByRole("alert").some((node) =>
        (node.textContent ?? "").includes("clone is in use"),
      );
      const toasted = useToastStore
        .getState()
        .toasts.some((toast) => toast.message.includes("clone is in use"));
      expect(inline || toasted).toBe(true);
    });
    expect(mockApi.deleteReferenceRepo).toHaveBeenCalledTimes(1);
  });
});
