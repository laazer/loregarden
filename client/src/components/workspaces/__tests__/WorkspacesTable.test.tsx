import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { canaryApi, type WorkspaceCanaries } from "../../../api/canaryApi";
import { localInstancesApi } from "../../../api/localInstancesApi";
import type { InstallState, WorkspaceIntegration } from "../../../api/localInstancesTypes";
import { api } from "../../../api/client";
import { ticketPath } from "../../../lib/appNavigation";
import { pushToast } from "../../../state/toastStore";
import canaryFixture from "../../../test/fixtures/prod-shape/canaries.json";
import { serverWideOff } from "../../canary/CanaryCell";
import { WorkspacesTable } from "../WorkspacesTable";

jest.mock("../../../api/localInstancesApi", () => ({
  localInstancesApi: { integration: jest.fn(), installPullRequest: jest.fn() },
}));
jest.mock("../../../api/client", () => ({
  api: {
    createWorkspaceRepository: jest.fn(),
    approvals: jest.fn(),
    tickets: jest.fn(),
    ticketStatusSummary: jest.fn(),
  },
}));
jest.mock("../../../api/canaryApi", () => ({
  ...jest.requireActual("../../../api/canaryApi"),
  canaryApi: { list: jest.fn(), workspace: jest.fn() },
}));
jest.mock("../../../state/toastStore", () => ({
  ...jest.requireActual("../../../state/toastStore"),
  pushToast: jest.fn(),
}));
// The setup dialog's panels have their own tests.
jest.mock("../WorkspaceSetupDialog", () => ({
  WorkspaceSetupDialog: ({ workspace }: { workspace: { name: string } | null }) =>
    workspace ? <div role="dialog" aria-label={`Set up ${workspace.name}`} /> : null,
}));

const integrationApi = localInstancesApi.integration as jest.Mock;
const installPullRequest = localInstancesApi.installPullRequest as jest.Mock;
const mockApi = api as jest.Mocked<typeof api>;
const status = (counts = {}) => ({ in_progress: 0, running: 0, awaiting: 0, queued: 0, ...counts }) as never;
const listCanaries = canaryApi.list as jest.Mock;
/** The API's own response over the prod-shape scenario: the live nights of 2026-12-06 to -09. */
const canaries = canaryFixture as unknown as WorkspaceCanaries[];

const STATES: Record<string, [InstallState, InstallState]> = {
  blobert: ["current", "outdated"],
  loregarden: ["built_in", "built_in"],
};

function integrationFor(slug: string): WorkspaceIntegration {
  const [hooks, docs] = STATES[slug];
  return {
    slug,
    repo_root: `/w/${slug}`,
    installers: [
      { installer: "hooks", state: hooks, detail: "" },
      { installer: "docs", state: docs, detail: "" },
    ],
  };
}

const workspace = (slug: string, name: string) => ({ slug, name, repo_root: `/w/${slug}`, entries: [] }) as never;
const summary = (slug: string, tickets: number, blocked: number) =>
  [slug, { slug, repo_state: "repository", archived_at: null, ticket_count: tickets, blocked_count: blocked }] as const;

function renderTable() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <WorkspacesTable
          workspaces={[workspace("loregarden", "loregarden"), workspace("blobert", "Blobert")]}
          summaries={new Map([summary("loregarden", 1623, 8), summary("blobert", 164, 17)]) as never}
          onArchive={jest.fn()}
          archivingSlug={null}
          caption="Active workspaces"
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const names = () =>
  within(screen.getByRole("table"))
    .getAllByRole("rowheader")
    .map((cell) => cell.querySelector("a")?.textContent);

beforeEach(() => {
  integrationApi.mockReset().mockImplementation(async (slug: string) => integrationFor(slug));
  installPullRequest.mockReset();
  listCanaries.mockReset().mockResolvedValue(canaries);
  mockApi.approvals.mockReset().mockResolvedValue([]);
  mockApi.tickets.mockReset().mockResolvedValue([]);
  mockApi.ticketStatusSummary.mockReset().mockResolvedValue(status());
  (pushToast as jest.Mock).mockReset();
});

describe("WorkspacesTable", () => {
  it("breaks a tie by what setup needs, each name a link to its dashboard", async () => {
    renderTable();
    await screen.findByText("AGENTS.md outdated");
    expect(names()).toEqual(["Blobert", "loregarden"]);
    expect(screen.getByRole("link", { name: "Blobert" })).toHaveAttribute("href", "/workspaces/blobert");
  });

  it("leads with the workspace that has most waiting on a person, counted as its dashboard counts", async () => {
    const stuck = (workspace_slug: string, state: string, blocked_on: string | null) => ({ workspace_slug, state, blocked_on });
    mockApi.approvals.mockResolvedValue([{ workspace_slug: "loregarden" }] as never);
    mockApi.tickets.mockResolvedValue([
      stuck("loregarden", "blocked", "person"),
      stuck("loregarden", "parked", null),
      // Waiting on other tickets is nobody's to clear here.
      stuck("blobert", "blocked", "tickets"),
      stuck("blobert", "blocked", "agent"),
    ] as never);
    mockApi.ticketStatusSummary.mockImplementation(async (slug) =>
      slug === "loregarden" ? status({ in_progress: 123 }) : status({ in_progress: 19, running: 1, queued: 2 }),
    );
    renderTable();

    expect(await screen.findByText("1 approval · 1 blocked · 1 parked")).toBeInTheDocument();
    await screen.findByText("AGENTS.md outdated");
    // Blobert's setup problem no longer outranks what waits on a person.
    expect(names()).toEqual(["loregarden", "Blobert"]);
    expect(screen.getByRole("columnheader", { name: /Waiting on you/ })).toHaveAttribute("aria-sort", "descending");
    const [, loregarden, blobert] = screen.getAllByRole("row");
    expect(within(loregarden).getByText("3")).toBeInTheDocument();
    expect(loregarden).toHaveTextContent("123 all idle");
    expect(blobert).toHaveTextContent("1 blocked");
    expect(blobert).toHaveTextContent("19 1 running, 2 queued");
  });

  it("says what waits on you did not load rather than showing nothing waiting", async () => {
    mockApi.approvals.mockRejectedValue(new Error("server unreachable"));
    renderTable();
    expect(await screen.findAllByText("Not loaded")).toHaveLength(2);
    expect(screen.queryByText("Nothing")).not.toBeInTheDocument();
  });

  it("opens a pull request only after confirming, then shows its link in place of the button", async () => {
    let finish: (value: unknown) => void = () => {};
    installPullRequest.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    renderTable();
    await userEvent.click(await screen.findByRole("button", { name: "Update AGENTS.md in Blobert…" }));
    expect(installPullRequest).not.toHaveBeenCalled();

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Your checkout at /w/blobert is not touched");
    await userEvent.click(within(dialog).getByRole("button", { name: "Open pull request" }));
    expect(installPullRequest).toHaveBeenCalledWith("blobert", "docs");
    // In flight: the dialog holds, and so does every other fix button.
    expect(within(dialog).getByRole("button", { name: "Opening pull request…" })).toBeDisabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    finish({ outcome: "opened", detail: "https://github.com/laazer/blobert/pull/42" });
    const link = await screen.findByRole("link", { name: "laazer/blobert#42 opened ↗" });
    expect(link).toHaveAttribute("href", "https://github.com/laazer/blobert/pull/42");
    expect(screen.queryByRole("button", { name: /Update AGENTS.md/ })).not.toBeInTheDocument();
    expect(pushToast).toHaveBeenCalledWith(expect.objectContaining({ tone: "success", title: "Opened laazer/blobert#42" }));
  });

  it("keeps the dialog open with the reason when the pull request fails", async () => {
    installPullRequest.mockRejectedValue(new Error("gh has no token for 'laazer'"));
    renderTable();
    await userEvent.click(await screen.findByRole("button", { name: "Update AGENTS.md in Blobert…" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Open pull request" }));
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("no token for 'laazer'");
  });

  it("says so when the branch already carries the block", async () => {
    installPullRequest.mockResolvedValue({ outcome: "no_change", detail: "ok: already current" });
    renderTable();
    await userEvent.click(await screen.findByRole("button", { name: "Update AGENTS.md in Blobert…" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Open pull request" }));
    await waitFor(() =>
      expect(pushToast).toHaveBeenCalledWith(expect.objectContaining({ title: "Nothing to change in Blobert" })),
    );
  });

  it("keeps a failed check apart from a workspace that needs nothing", async () => {
    integrationApi.mockImplementation(async (slug: string) => {
      if (slug === "blobert") throw new Error("installer timed out");
      return integrationFor(slug);
    });
    renderTable();
    expect(await screen.findByText(/Check failed: installer timed out/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(integrationApi.mock.calls.filter(([slug]) => slug === "blobert")).toHaveLength(2));
  });

  it("opens setup from the row's menu", async () => {
    renderTable();
    await userEvent.click(await screen.findByRole("button", { name: "Blobert actions" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Set up…" }));
    expect(screen.getByRole("dialog", { name: "Set up Blobert" })).toBeInTheDocument();
  });
});

describe("WorkspacesTable canary column", () => {
  const canaryCell = async (rowName: string) => {
    const link = await screen.findByRole("link", { name: rowName });
    const row = link.closest("tr");
    if (!row) throw new Error(`no row for ${rowName}`);
    return within(row as HTMLElement);
  };

  it("names where last night's canary stopped and why, and the nights before it", async () => {
    renderTable();
    const blobert = await canaryCell("Blobert");

    expect(await blobert.findByText(/Failed at ac_gate/, { selector: ".canary-outcome" })).toBeInTheDocument();
    expect(blobert.getByText(/control plane is read only from this run/)).toBeInTheDocument();
    // Its ticket is gone, so its id is named rather than linked.
    expect(blobert.getByText("blobert-nightly-canary-4 (purged)")).toBeInTheDocument();
    const strip = blobert.getByRole("list", { name: "Last 4 nights" });
    expect(within(strip).getByText("2026-12-07: Timed out at ui-design")).toBeInTheDocument();
  });

  it("links the ticket a failed canary left behind", async () => {
    renderTable();
    const loregarden = await canaryCell("loregarden");

    expect(await loregarden.findByText(/Failed at implement/, { selector: ".canary-outcome" })).toBeInTheDocument();
    const kept = canaries.find((h) => h.workspace_slug === "loregarden")?.nights[0];
    expect(loregarden.getByRole("link", { name: kept?.ticket_external_id })).toHaveAttribute(
      "href",
      ticketPath(kept?.ticket_id ?? ""),
    );
    expect(loregarden.getByRole("list", { name: "Last 7 nights" })).toBeInTheDocument();
  });

  it("sorts the workspaces whose canary is failing first", async () => {
    listCanaries.mockResolvedValue(
      canaries.map((h) =>
        h.workspace_slug === "loregarden"
          ? { ...h, nights: [{ ...h.nights[0], status: "passed", failed_at: "", failed_stage: "", cause: "" }] }
          : h,
      ),
    );
    renderTable();
    await screen.findByText(/Failed at ac_gate/, { selector: ".canary-outcome" });

    await userEvent.click(screen.getByRole("button", { name: "Canary" }));

    expect(screen.getByRole("columnheader", { name: /Canary/ })).toHaveAttribute("aria-sort", "descending");
    expect(names()).toEqual(["Blobert", "loregarden"]);
  });

  it("says the history did not load rather than showing no canary", async () => {
    listCanaries.mockRejectedValue(new Error("server unreachable"));
    renderTable();
    const blobert = await canaryCell("Blobert");

    expect(await blobert.findByText("Not loaded")).toBeInTheDocument();
    expect(blobert.queryByText(/Not run yet/)).toBeNull();
  });

  it("says when a workspace has no canary yet, and why one never runs", async () => {
    listCanaries.mockResolvedValue([
      { workspace_slug: "loregarden", switch: "on", utc_hour: 7, nights: [] },
      { workspace_slug: "blobert", switch: "off_for_workspace", utc_hour: 7, nights: [] },
    ]);
    renderTable();

    expect(await screen.findByText("Not run yet; the first starts at 07:00 UTC.")).toBeInTheDocument();
    expect(screen.getByText(/Off for this workspace \(its profile sets canary.enabled: false\)/)).toBeInTheDocument();
  });

  it("drops the column when canaries are off for every workspace", async () => {
    const sandboxed = canaries.map((h) => ({ ...h, switch: "sandbox" as const }));
    listCanaries.mockResolvedValue(sandboxed);
    renderTable();
    await waitFor(() => expect(screen.queryByRole("columnheader", { name: /Canary/ })).toBeNull());

    expect(screen.queryByText(/Failed at ac_gate/)).toBeNull();
    expect(serverWideOff(sandboxed)).toBe("Not run on a sandbox server.");
    expect(serverWideOff(canaries)).toBeNull();
    expect(serverWideOff([])).toBeNull();
  });

  it("renders a cause's backticked names as code, and leaves an unpaired backtick as text", async () => {
    listCanaries.mockResolvedValue(
      canaries.map((h) =>
        h.workspace_slug === "blobert"
          ? { ...h, nights: [{ ...h.nights[0], cause: "still awaiting at `gate` after 8 hours; stray ` here." }] }
          : h,
      ),
    );
    renderTable();
    const blobert = await canaryCell("Blobert");

    const cause = await blobert.findByText(/still awaiting at/);
    expect(within(cause).getByText("gate").tagName).toBe("CODE");
    expect(cause.textContent).toBe("still awaiting at gate after 8 hours; stray ` here.");
  });
});
