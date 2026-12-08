/**
 * Deleting a repo from a workspace's reference catalog.
 *
 * `ReferenceRepoPicker` is the *catalog* list (checkboxes over
 * `api.referenceRepos(workspaceSlug)`), which is the list a repo exists in, so
 * it is where a repo is destroyed. `ReferenceReposSection`'s per-session
 * `Detach <slug>` is a different action on a different list and is unchanged —
 * the two must stay distinguishable by accessible name.
 *
 * Measured 2026-11-02: `reference_repos` holds 0 rows in every workspace, so
 * this list is empty on live data and its Delete is proved by these tests
 * rather than by the sandbox. That same zero is why the list's three read
 * states are in scope: today it renders nothing for three different reasons.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import { api } from "../../../api/client";
import type { ReferenceRepo, TicketStudioSession } from "../../../api/types";
import { ReferenceRepoPicker, ReferenceReposSection } from "../ReferenceRepos";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

const REPO: ReferenceRepo = {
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
};

function renderPicker(selectedIds: string[] = [], onChange = jest.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <ReferenceRepoPicker workspaceSlug="loregarden" selectedIds={selectedIds} onChange={onChange} />
    </QueryClientProvider>,
  );
  return { ...view, onChange, client };
}

async function openDelete() {
  fireEvent.click(
    await screen.findByRole("button", { name: `Delete ${REPO.slug} from the catalog` }),
  );
  return screen.findByRole("dialog");
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.referenceRepos.mockResolvedValue([REPO]);
});

describe("the catalog list's three read states (design decision 14)", () => {
  it("draws a skeleton while the catalog is on the wire", async () => {
    mockApi.referenceRepos.mockReturnValue(new Promise(() => {}));
    renderPicker();
    expect(await screen.findByTestId("pane-skeleton")).toBeInTheDocument();
  });

  it("says the catalog is empty, differently from a failure", async () => {
    mockApi.referenceRepos.mockResolvedValue([]);
    renderPicker();
    expect(
      await screen.findByText("No repo is in this workspace's catalog yet — add one below."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("surfaces a failed catalog fetch instead of rendering an empty list", async () => {
    mockApi.referenceRepos.mockRejectedValue(new ApiError(500, "database is locked"));
    renderPicker();
    expect(await screen.findByRole("alert")).toHaveTextContent(/database is locked/);
    expect(
      screen.queryByText("No repo is in this workspace's catalog yet — add one below."),
    ).not.toBeInTheDocument();
  });
});

describe("the catalog Delete control", () => {
  it("is a sibling of the checkbox, so clicking it does not tick the repo", async () => {
    const { onChange } = renderPicker();
    const button = await screen.findByRole("button", {
      name: `Delete ${REPO.slug} from the catalog`,
    });
    // Nested in the <label>, a click on the way to the confirm would toggle the tick.
    expect(button.closest("label")).toBeNull();
    fireEvent.click(button);
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("checkbox", { name: REPO.slug })).not.toBeChecked();
  });

  it("is distinguishable by name from the per-session Detach", async () => {
    const session = {
      id: "session-1", workspace_slug: "loregarden", title: "t", brief: "",
      parent_ticket_id: null, parent_ticket_title: "", status: "draft", summary: "",
      clarifying_questions: [], clarifying_answers: [], clarifying_resolved: true,
      draft: [], messages: [],
      runtime: { cli_adapter: "", claude_model: "", cursor_model: "", lmstudio_base_url: "", lmstudio_model: "" },
      is_preview: false, imported_tickets: [], reference_repos: [REPO], survey: [],
      created_at: "2026-07-27T00:00:00Z", updated_at: "2026-07-27T00:00:00Z",
    } as unknown as TicketStudioSession;  // prettier-ignore
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ReferenceRepoPicker workspaceSlug="loregarden" selectedIds={[]} onChange={jest.fn()} />
        <ReferenceReposSection session={session} />
      </QueryClientProvider>,
    );
    expect(
      await screen.findByRole("button", { name: `Delete ${REPO.slug} from the catalog` }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: `Detach ${REPO.slug}` })).toBeInTheDocument();
    // One name must not match the other's query.
    expect(screen.queryAllByRole("button", { name: `Detach ${REPO.slug}` })).toHaveLength(1);
  });
});

describe("the catalog delete confirm (design decision 15)", () => {
  it("is named for the action, and says the sessions that used the repo stay readable", async () => {
    renderPicker();
    const dialog = await openDelete();
    expect(dialog).toHaveAccessibleName(`Delete ${REPO.slug} from the catalog?`);
    expect(within(dialog).getByRole("button", { name: `Delete ${REPO.slug}` })).toBeInTheDocument();
    expect(dialog.textContent ?? "").toMatch(/sessions.*(stay|still) readable/i);
  });

  it("offers the clone removal unchecked, because the clone is re-fetchable and the row is not", async () => {
    renderPicker();
    const dialog = await openDelete();
    const clone = within(dialog).getByRole("checkbox", {
      name: `Also delete the clone at ${REPO.local_path}`,
    });
    expect(clone).not.toBeChecked();
  });

  it("passes the clone flag through to the delete, and invalidates the catalog", async () => {
    mockApi.deleteReferenceRepo.mockResolvedValue({ ok: true });
    const { client } = renderPicker();
    const invalidate = jest.spyOn(client, "invalidateQueries");
    const dialog = await openDelete();
    fireEvent.click(
      within(dialog).getByRole("checkbox", { name: `Also delete the clone at ${REPO.local_path}` }),
    );
    mockApi.referenceRepos.mockResolvedValue([]);

    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${REPO.slug}` }));

    await waitFor(() => expect(mockApi.deleteReferenceRepo).toHaveBeenCalledWith(REPO.id, true));
    await waitFor(() =>
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ["reference-repos", "loregarden"] }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() => expect(screen.queryByText(REPO.slug)).not.toBeInTheDocument());
  });

  it("defaults to keeping the clone when the box is left alone", async () => {
    mockApi.deleteReferenceRepo.mockResolvedValue({ ok: true });
    renderPicker();
    const dialog = await openDelete();
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${REPO.slug}` }));
    await waitFor(() => expect(mockApi.deleteReferenceRepo).toHaveBeenCalledWith(REPO.id, false));
  });

  it("drops a deleted repo from the session being composed", async () => {
    mockApi.deleteReferenceRepo.mockResolvedValue({ ok: true });
    const { onChange } = renderPicker([REPO.id, "repo-2"]);
    const dialog = await openDelete();
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${REPO.slug}` }));
    // Otherwise the session is left holding an id that no longer exists.
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(["repo-2"]));
  });

  it("keeps the confirm open and names a failed delete", async () => {
    mockApi.deleteReferenceRepo.mockRejectedValue(new ApiError(500, "clone is in use"));
    renderPicker();
    const dialog = await openDelete();
    fireEvent.click(within(dialog).getByRole("button", { name: `Delete ${REPO.slug}` }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/clone is in use/);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});
