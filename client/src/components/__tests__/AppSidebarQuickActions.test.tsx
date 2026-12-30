/**
 * Right-clicking a sidebar page opens its quick actions (Memory → Add Reference).
 *
 * The add form itself is the reference library's own, covered in
 * `ReferenceLibraryTab.test.tsx`; here the claims are the menu's: it opens only
 * on pages that have actions, Add Reference opens that form over the current
 * page without navigating, a link action goes to its URL, and the menu can be
 * opened, operated and dismissed from the keyboard.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";

import { AppSidebar } from "../AppSidebar";
import { api } from "../../api/client";
import { versionApi, type RunningVersion } from "../../api/versionApi";
import type { LibraryRow } from "../../api/referenceLibraryApi";
import { machinePath, memoryAutoRereviewPath, studioPath } from "../../lib/appNavigation";
import { fetchSidebarEntries, fetchViews } from "../../lib/viewsApi";

jest.mock("../../api/client");
const mockApi = api as jest.Mocked<typeof api>;

jest.mock("../../api/versionApi", () => ({ versionApi: { running: jest.fn() } }));
const mockVersion = versionApi.running as jest.MockedFunction<typeof versionApi.running>;

jest.mock("../../lib/viewsApi", () => ({
  ...jest.requireActual("../../lib/viewsApi"),
  fetchViews: jest.fn(),
  fetchSidebarEntries: jest.fn(),
}));

const mockFetchViews = fetchViews as jest.MockedFunction<typeof fetchViews>;
const mockFetchEntries = fetchSidebarEntries as jest.MockedFunction<typeof fetchSidebarEntries>;

function Location() {
  const location = useLocation();
  return <span data-testid="location">{`${location.pathname}${location.search}`}</span>;
}

let qc: QueryClient;

function renderSidebar(workspaceSlug = "loregarden") {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/"]}>
        <AppSidebar workspaceSlug={workspaceSlug} onOpenSettings={jest.fn()} />
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockFetchEntries.mockResolvedValue([]);
  mockFetchViews.mockResolvedValue([]);
  mockApi.workspaces.mockResolvedValue([
    { id: "w1", slug: "loregarden", name: "loregarden", archived_at: null },
  ] as Awaited<ReturnType<typeof api.workspaces>>);
  mockApi.initiatives.mockResolvedValue([]);
  mockApi.referenceTopics.mockResolvedValue([]);
  mockApi.usage.mockResolvedValue({ near_limit: false, warnings: [], providers: [] } as unknown as Awaited<
    ReturnType<typeof api.usage>
  >);
});

test("right-clicking Memory offers Add Reference, which opens the add form over the current page", async () => {
  renderSidebar();
  const memory = await screen.findByRole("link", { name: "Memory" });

  const event = fireEvent.contextMenu(memory, { clientX: 40, clientY: 200 });
  // The browser's own menu would cover ours.
  expect(event).toBe(false);

  const menu = screen.getByRole("menu", { name: "Memory quick actions" });
  const item = screen.getByRole("menuitem", { name: "Add Reference…" });
  expect(menu).toContainElement(item);
  await waitFor(() => expect(item).toHaveFocus());

  fireEvent.click(item);
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  const form = await screen.findByRole("form", { name: "Add a reference" });
  // The operator stays where they were.
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);

  fireEvent.keyDown(within(form).getByRole("textbox", { name: "URL" }), { key: "Escape" });
  expect(screen.queryByRole("form", { name: "Add a reference" })).not.toBeInTheDocument();
});

test("adding a reference from the quick action closes the form and stays on the page", async () => {
  mockApi.addReferenceSource.mockResolvedValue({
    source: { id: "new1", name: "retry-kit" } as LibraryRow,
    attached: ["loregarden"],
    scoped_pass: null,
    initiatives_linked: [],
  });
  renderSidebar();
  fireEvent.contextMenu(await screen.findByRole("link", { name: "Memory" }), { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "Add Reference…" }));
  const form = await screen.findByRole("form", { name: "Add a reference" });

  fireEvent.change(within(form).getByRole("textbox", { name: "URL" }), {
    target: { value: "https://github.com/acme/retry-kit" },
  });
  fireEvent.change(within(form).getByRole("textbox", { name: /What should the survey answer from it\?/ }), {
    target: { value: "How do they retry?" },
  });
  fireEvent.change(within(form).getByRole("textbox", { name: /Why this one\?/ }), { target: { value: "A retry ledger" } });
  await waitFor(() => expect(within(form).getByRole("button", { name: "Add to queue" })).toBeEnabled());
  fireEvent.click(within(form).getByRole("button", { name: "Add to queue" }));

  await waitFor(() => expect(screen.queryByRole("form", { name: "Add a reference" })).not.toBeInTheDocument());
  expect(mockApi.addReferenceSource).toHaveBeenCalledWith(
    expect.objectContaining({ url: "https://github.com/acme/retry-kit", workspace_slugs: ["loregarden"] }),
  );
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
});

test("Memory also offers Auto Re-review, which opens the library's auto re-review settings", async () => {
  renderSidebar();
  fireEvent.contextMenu(await screen.findByRole("link", { name: "Memory" }), { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "Auto Re-review…" }));
  expect(screen.getByTestId("location")).toHaveTextContent(memoryAutoRereviewPath());
});

test("a page with no quick actions keeps the browser's menu", async () => {
  renderSidebar();
  const home = await screen.findByRole("link", { name: "Home" });

  expect(fireEvent.contextMenu(home)).toBe(true);
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
});

test("Escape closes the menu and returns focus to the row", async () => {
  renderSidebar();
  const memory = await screen.findByRole("link", { name: "Memory" });
  memory.focus();

  // The ContextMenu key and Shift+F10 fire contextmenu with no pointer position.
  fireEvent.contextMenu(memory, { clientX: 0, clientY: 0 });
  const item = screen.getByRole("menuitem", { name: "Add Reference…" });
  await waitFor(() => expect(item).toHaveFocus());

  fireEvent.keyDown(item, { key: "Escape" });
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  expect(memory).toHaveFocus();
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
});

test("a press outside the menu closes it without navigating", async () => {
  renderSidebar();
  const memory = await screen.findByRole("link", { name: "Memory" });

  fireEvent.contextMenu(memory, { clientX: 40, clientY: 200 });
  expect(screen.getByRole("menu")).toBeInTheDocument();

  fireEvent.mouseDown(document.body);
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
});

test("right-clicking Machine offers Usage, which opens the usage dialog over the current page", async () => {
  // Usage is machine-wide, so it opens with no workspace chosen too.
  renderSidebar("");
  fireEvent.contextMenu(await screen.findByRole("link", { name: "Machine" }), { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "Usage…" }));

  const dialog = await screen.findByRole("dialog", { name: /usage/i });
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
  await waitFor(() => expect(mockApi.usage).toHaveBeenCalled());

  fireEvent.click(within(dialog).getAllByRole("button", { name: "Close" })[0]);
  await waitFor(() => expect(screen.queryByRole("dialog", { name: /usage/i })).not.toBeInTheDocument());
});

const COMMIT = { sha: "495c59940d5f", short: "495c599", subject: "feat(inbox): review kit", committed_at: "" };

function runningVersion(overrides: Partial<RunningVersion> = {}): RunningVersion {
  return {
    main: COMMIT,
    main_error: "",
    server: { running: COMMIT, behind: 0, error: "" },
    booted_at: new Date().toISOString(),
    client: null,
    follow: { state: "current", detail: "serving 495c599", at: "" },
    follow_error: "",
    ...overrides,
  };
}

function openVersions() {
  return screen.findByRole("link", { name: "Machine" }).then((machine) => {
    fireEvent.contextMenu(machine, { clientX: 40, clientY: 200 });
    fireEvent.click(screen.getByRole("menuitem", { name: "Versions…" }));
    return screen.findByRole("dialog", { name: "Versions" });
  });
}

describe("Machine → Versions…", () => {
  afterEach(() => document.head.querySelector('meta[name="loregarden-commit"]')?.remove());

  test("says whether the server and this page run main, and offers a reload when the page is behind", async () => {
    // "Is there a way to tell if the server picked the changes up?"
    document.head.insertAdjacentHTML("beforeend", '<meta name="loregarden-commit" content="1111111aaaa" />');
    mockVersion.mockResolvedValue(
      runningVersion({
        server: { running: COMMIT, behind: 1, error: "" },
        follow: { state: "waiting_for_idle", detail: "2 runs", at: "" },
        client: { running: { ...COMMIT, sha: "1111111aaaa", short: "1111111" }, behind: 2, error: "" },
      }),
    );
    renderSidebar("");
    const dialog = await openVersions();

    expect(await within(dialog).findByText(/1 server change on main not running yet/)).toBeInTheDocument();
    expect(within(dialog).getByText(/2 client changes on main since this page loaded/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Reload this page" })).toBeInTheDocument();
    expect(mockVersion).toHaveBeenCalledWith("1111111aaaa");
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Versions" })).not.toBeInTheDocument());
  });

  test("offers no reload when both halves run main", async () => {
    document.head.insertAdjacentHTML("beforeend", '<meta name="loregarden-commit" content="495c59940d5f" />');
    mockVersion.mockResolvedValue(runningVersion({ client: { running: COMMIT, behind: 0, error: "" } }));
    renderSidebar();
    const dialog = await openVersions();

    expect(await within(dialog).findByText("Running main's server code")).toBeInTheDocument();
    expect(within(dialog).getByText("Running main's client code")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Reload this page" })).not.toBeInTheDocument();
  });

  test("a poll that fails after a good read keeps the versions and says they may be stale", async () => {
    mockVersion.mockResolvedValueOnce(runningVersion()).mockRejectedValue(new Error("server restarting"));
    renderSidebar();
    const dialog = await openVersions();
    expect(await within(dialog).findByText("Running main's server code")).toBeInTheDocument();

    // The next poll, without waiting out the 10s interval.
    await act(async () => {
      await qc.refetchQueries({ queryKey: ["running-version"] });
    });
    expect(mockVersion).toHaveBeenCalledTimes(2);

    expect(await within(dialog).findByText(/may be out of date/)).toHaveTextContent("server restarting");
    expect(within(dialog).getByText("Running main's server code")).toBeInTheDocument();
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
  });

  test("a failed read names the failure and can be retried", async () => {
    mockVersion.mockRejectedValueOnce(new Error("server unreachable")).mockResolvedValue(runningVersion());
    renderSidebar();
    const dialog = await openVersions();

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The versions didn’t load");
    fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    expect(await within(dialog).findByText("Running main's server code")).toBeInTheDocument();
  });
});

test("Machine's tab actions go straight to that tab", async () => {
  renderSidebar();
  fireEvent.contextMenu(await screen.findByRole("link", { name: "Machine" }), { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "Disk" }));
  expect(screen.getByTestId("location")).toHaveTextContent(machinePath("disk"));
});

test("Work items offers its views, opening the list already filtered", async () => {
  renderSidebar();
  fireEvent.contextMenu(await screen.findByRole("link", { name: "Work items" }), { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "Blocked" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/work-items?view=blocked");
});

test("Studios offers New Agent in place and Gate Studio by link", async () => {
  renderSidebar();
  const studios = await screen.findByRole("link", { name: "Studios" });

  fireEvent.contextMenu(studios, { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "New Agent…" }));
  expect(await screen.findByRole("dialog", { name: /agent/i })).toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
  fireEvent.keyDown(screen.getByRole("dialog", { name: /agent/i }), { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog", { name: /agent/i })).not.toBeInTheDocument());

  fireEvent.contextMenu(studios, { clientX: 40, clientY: 200 });
  expect(screen.queryByRole("menuitem", { name: /ticket session/i })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("menuitem", { name: "Gate Studio" }));
  expect(screen.getByTestId("location")).toHaveTextContent(studioPath("gates"));
});

test("a workspace-scoped action still asks for a workspace when none is chosen", async () => {
  renderSidebar("");
  fireEvent.contextMenu(await screen.findByRole("link", { name: "Memory" }), { clientX: 40, clientY: 200 });
  fireEvent.click(screen.getByRole("menuitem", { name: "Add Reference…" }));
  expect(screen.queryByRole("form", { name: "Add a reference" })).not.toBeInTheDocument();
});
